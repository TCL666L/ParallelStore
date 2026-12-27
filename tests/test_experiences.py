import json
from pathlib import Path
from threading import Event, Thread

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.ai import DeepSeek
from backend.app import create_app
from backend.db import Database
from backend.seed import initialize_demo

M1 = {"region": "south", "store_id": "sc-nanshan", "manager_id": "m-xucheng", "role": "manager"}
M2 = {"region": "south", "store_id": "sc-tianhe", "manager_id": "m-hean", "role": "manager"}
BJ = {"region": "beijing", "store_id": "bj-xidan", "manager_id": "m-linqiao", "role": "manager"}


class FakeModel:
    configured = True

    def __init__(self):
        self.responses = []
        self.calls = []

    def complete(self, messages):
        self.calls.append(messages)
        answer = self.responses.pop(0)
        return answer if isinstance(answer, str) else json.dumps(answer, ensure_ascii=False)


@pytest.fixture
def system(tmp_path):
    path = tmp_path / "test.sqlite3"
    assert initialize_demo(Database(path)) == 5
    fake = FakeModel()
    with TestClient(create_app(path, fake)) as client:
        yield client, fake, path


def start(client, scope=M1, mode="manual"):
    reply = client.post("/api/drafts", json={"scope": scope, "mode": mode})
    assert reply.status_code == 201, reply.text
    return reply.json()


def submit(client, draft, endpoint, scope=M1, **payload):
    return client.post("/api/drafts/{}/{}".format(draft["id"], endpoint), json={
        "scope": scope, "revision": draft["revision"], **payload,
    })


def confirm(client, draft, experience, scope=M1):
    if experience.get("category") == "价格促销" and experience.get("execution_status") is None:
        experience = {**experience, "execution_status": "active"}
    if experience.get("category") == "价格促销" and experience.get("strategy_type") is None:
        strategy = "unit_markdown" if experience.get("markdown_amount") is not None and experience.get("discount_pct") is None else "unit_discount"
        experience = {**experience, "strategy_type": strategy}
    return submit(client, draft, "confirm", scope, confirmed=True, experience=experience)


def record(category="价格促销", **extra):
    return {
        "title": "南山门店换季经验", "category": category,
        "action": "轻薄外套打九折" if category == "价格促销" else "把轻薄外套移到入口陈列",
        **extra,
    }


def progress(client, region="south"):
    response = client.get("/api/regions/{}/progress".format(region))
    assert response.status_code == 200
    result = response.json()
    return result["open"], [item["count"] for item in result["criteria"]]


def extracted(fields):
    return {"action": "extract", "experience": fields}


def priced_evidence(first, second):
    return record(discount_pct=90, product="羽绒服", action=second, evidence={
        "title": [{"turn": 1, "quote": first}],
        "category": [{"turn": 3, "quote": second}],
        "action": [{"turn": 3, "quote": second}],
        "product": [{"turn": 1, "quote": first}],
        "discount_pct": [{"turn": 3, "quote": second}],
    })


def test_region_isolation_search_and_details(system):
    client, _, _ = system
    assert [item["id"] for item in client.get("/api/regions/south/experiences").json()] == ["PS-SC-001"]
    assert client.get("/api/regions/south/experiences/PS-BJ-001").status_code == 404
    assert client.get("/api/regions/south/experiences", params={"q": "风衣"}).json() == []
    assert len(client.get("/api/regions/east/experiences", params={"q": "风衣"}).json()) == 1
    assert len(client.get("/api/regions/east/experiences", params={"store": "ec-hubin", "category": "商品陈列"}).json()) == 1
    assert client.get("/api/regions/east/experiences", params={"store": "bj-xidan"}).json() == []


def test_store_manager_region_roles_and_draft_isolation(system):
    client, _, _ = system
    config = client.get("/api/config").json()
    assert all(len(region["stores"]) == 2 for region in config["regions"])
    assert set(config) == {"regions", "model_configured"}
    body = {"scope": {**M1, "manager_id": M2["manager_id"]}, "mode": "manual"}
    assert client.post("/api/drafts", json=body).status_code == 422
    body["scope"] = {**M1, "region": "east"}
    assert client.post("/api/drafts", json=body).status_code == 422
    body["scope"] = {**M1, "role": "regional"}
    assert client.post("/api/drafts", json=body).status_code == 403
    draft = start(client)
    assert submit(client, draft, "cancel", M2).status_code == 404
    assert submit(client, draft, "cancel", BJ).status_code == 404
    assert client.post("/api/experiences/PS-SC-001/edit", json=M1).status_code == 403


def test_manual_creation_requires_confirmation_and_sets_system_fields(system):
    client, _, _ = system
    draft = start(client)
    assert submit(client, draft, "confirm", confirmed=False, experience=record()).status_code == 422
    assert submit(client, draft, "confirm", confirmed=1, experience=record()).status_code == 422
    assert confirm(client, draft, record(region="east")).status_code == 422
    saved = confirm(client, draft, record())
    assert saved.status_code == 201, saved.text
    entry = saved.json()
    assert entry["store_id"] == M1["store_id"] and entry["manager_id"] == M1["manager_id"]
    assert entry["version"] == 1 and entry["verification"] == "待验证"
    assert entry["experience"]["evidence"]["action"][0]["quote"].endswith("轻薄外套打九折")
    assert confirm(client, draft, record()).status_code == 409


def test_unconfirmed_and_cancelled_drafts_are_excluded(system):
    client, fake, _ = system
    fake.responses = [extracted({"title": None})]
    draft = start(client, mode="interview")
    ready = submit(client, draft, "interview", operation="reply", message="我们整理了外套。").json()
    assert ready["state"] == "review"
    assert progress(client) == (False, [1, 1, 0])
    assert submit(client, ready, "cancel").json()["state"] == "cancelled"
    assert confirm(client, ready, record(discount_pct=90)).status_code == 409
    assert progress(client) == (False, [1, 1, 0])


def test_version_history_original_sources_and_racing_updates(system):
    client, _, _ = system
    first = confirm(client, start(client), record(discount_pct=90)).json()
    destination = "/api/experiences/{}/edit".format(first["id"])
    draft = client.post(destination, json=M1).json()
    stale = client.post(destination, json=M1).json()
    edited = dict(first["experience"], title="南山外套促销调整")
    result = confirm(client, draft, edited)
    assert result.status_code == 201, result.text
    assert result.json()["version"] == 2
    assert result.json()["manager_id"] == first["manager_id"]
    assert result.json()["experience"]["evidence"]["title"] != first["experience"]["evidence"]["title"]
    assert result.json()["transcript"][:len(first["transcript"])] == first["transcript"]
    assert confirm(client, stale, edited).status_code == 409
    url = "/api/regions/south/experiences/" + first["id"]
    assert client.get(url + "?version=1").json()["experience"] == first["experience"]
    assert [entry["version"] for entry in client.get(url).json()["versions"]] == [2, 1]


def test_current_version_counts_once_and_losing_price_relocks(system):
    client, _, _ = system
    row = confirm(client, start(client), record(discount_pct=90)).json()
    assert progress(client) == (True, [2, 2, 1])
    draft = client.post("/api/experiences/{}/edit".format(row["id"]), json=M1).json()
    assert confirm(client, draft, record()).status_code == 201
    assert progress(client) == (False, [2, 2, 0])


def test_simulation_locked_without_distinct_stores_and_when_price_missing(system):
    client, _, _ = system
    url = "/api/regions/south/simulation"
    answer = client.get(url)
    assert answer.status_code == 409 and len(answer.json()["reasons"]) == 3
    assert confirm(client, start(client, M2), record(discount_pct=90), M2).status_code == 201
    assert progress(client) == (False, [1, 2, 1])
    assert client.get(url).status_code == 409


def test_unlock_and_continued_contribution(system):
    client, _, _ = system
    assert progress(client, "beijing") == progress(client, "east") == (True, [2, 2, 1])
    assert confirm(client, start(client), record(action="轻薄外套直接降价30元", markdown_amount=30)).status_code == 201
    http = client.get("/api/regions/south/simulation")
    assert http.status_code == 200 and http.json()["open"] and "经营推演" in http.json()["message"]
    assert confirm(client, start(client), record("商品陈列")).status_code == 201
    assert progress(client) == (True, [2, 3, 1])
    assert progress(client, "east") == (True, [2, 2, 1])


def test_model_context_and_human_confirmed_ai(system):
    client, fake, _ = system
    first = "去年冬天羽绒服卖不动"
    second = "库存超过一百件就打九折"
    fake.responses = [{"action": "ask", "question": "当时怎么定折扣和促销条件？"}, extracted(priced_evidence(first, second))]
    draft = start(client, mode="interview")
    asking = submit(client, draft, "interview", operation="reply", message=first).json()
    assert asking["questions"] == 1 and asking["transcript"][1]["role"] == "assistant"
    ready = submit(client, asking, "interview", operation="reply", message=second).json()
    prompt = json.loads(fake.calls[-1][1]["content"])
    assert [turn["text"] for turn in prompt["transcript"]] == [first, "当时怎么定折扣和促销条件？", second]
    assert ready["issues"] == []
    assert progress(client) == (False, [1, 1, 0])
    saved = confirm(client, ready, ready["experience"])
    assert saved.status_code == 201, saved.text
    assert saved.json()["provenance"] == "ai" and saved.json()["supports_simulation"]


def test_max_two_followups_and_finish(system):
    client, fake, _ = system
    question = {"action": "ask", "question": "还能补充当时的具体做法吗？"}
    fake.responses = [question, question, question, extracted({}), question, extracted({})]
    active = start(client, mode="interview")
    for message in ("第一段", "第二段", "第三段"):
        active = submit(client, active, "interview", operation="reply", message=message).json()
    assert active["questions"] == 2 and active["state"] == "review"
    assert len(fake.calls) == 4
    active = start(client, mode="interview")
    active = submit(client, active, "interview", operation="reply", message="我先说一点。").json()
    active = submit(client, active, "interview", operation="finish").json()
    assert active["state"] == "review" and len(fake.calls) == 6
    assert json.loads(fake.calls[-1][1]["content"])["remaining_questions"] == 0


@pytest.mark.parametrize("bad", ["not json", '{"action":"bad"}', " ", '{"action":"extract","experience":{"region":"south"}}'])
def test_invalid_json_gets_one_retry_and_manual_recovery(system, bad):
    client, fake, _ = system
    fake.responses = [bad, bad]
    active = start(client, mode="interview")
    result = submit(client, active, "interview", operation="reply", message="服装陈列进行了调整。")
    assert result.status_code == 502
    assert len(fake.calls) == 2 and len(fake.calls[1]) == 3
    recoverable = result.json()["draft"]
    assert recoverable["state"] == "open" and recoverable["experience"] is None
    manual = submit(client, recoverable, "manual").json()
    assert manual["provenance"] == "manual" and manual["transcript"][0]["text"] == "服装陈列进行了调整。"
    assert confirm(client, manual, record("商品陈列")).status_code == 201


@pytest.mark.parametrize("value", [{"discount_pct": 101}, {"discount_pct": "90"},
                                   {"discount_pct": 0}, {"markdown_amount": -5}, {"markdown_amount": 5.123}])
def test_bad_discount_or_markdown_rejected(system, value):
    client, fake, _ = system
    assert confirm(client, start(client), record(**value)).status_code == 422
    fake.responses = [extracted(record(**value)), extracted(record(**value))]
    draft = start(client, mode="interview")
    assert submit(client, draft, "interview", operation="reply", message="羽绒服促销").status_code == 502


@pytest.mark.parametrize("problem", ["missing_quote", "made_up_numbers", "different_discount", "unsupported_amount", "negated_discount"])
def test_unfounded_ai_data_is_flagged_and_never_saved(system, problem):
    client, fake, _ = system
    source = "轻薄外套打八五折，效果不错。"
    if problem == "negated_discount":
        source = "这次没有打八五折，效果不错。"
    ref = [{"turn": 1, "quote": source}]
    fields = record(action="调整轻薄外套促销", discount_pct=85,
                    evidence={key: ref for key in ("title", "category", "action", "discount_pct")})
    if problem == "missing_quote":
        fields["evidence"]["action"] = [{"turn": 1, "quote": "虚构原文"}]
    if problem == "made_up_numbers":
        fields["outcome"] = "销量提升20%"
        fields["evidence"]["outcome"] = ref
    if problem == "different_discount":
        fields["discount_pct"] = 90
    if problem == "unsupported_amount":
        fields["markdown_amount"] = 30
        fields["evidence"]["markdown_amount"] = ref
    fake.responses = [extracted(fields)]
    active = start(client, mode="interview")
    ready = submit(client, active, "interview", operation="reply", message=source).json()
    assert ready["issues"] and "复核" in " ".join(ready["issues"])
    blocked = confirm(client, ready, ready["experience"])
    assert blocked.status_code == 422 and "复核" in blocked.json()["detail"]
    assert progress(client) == (False, [1, 1, 0])
    if problem == "made_up_numbers":
        corrected = ready["experience"]
        corrected["outcome"] = "效果不错"
        assert confirm(client, ready, corrected).status_code == 201


def test_non_price_without_discount(system):
    client, _, _ = system
    draft = start(client)
    assert confirm(client, draft, record("商品陈列", discount_pct=90)).status_code == 422
    saved = confirm(client, draft, record("商品陈列", outcome="效果不错"))
    assert saved.status_code == 201 and not saved.json()["supports_simulation"]
    assert saved.json()["experience"]["discount_pct"] is None
    assert progress(client) == (False, [2, 2, 0])


@pytest.mark.parametrize("failure,status", [("timeout", 504), ("response", 401), ("network", 502)])
def test_model_http_failure_and_timeout(system, monkeypatch, failure, status):
    _, _, path = system
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-placeholder")
    provider = DeepSeek(Path(path).parent)

    def request(url, **kwargs):
        assert kwargs["json"]["response_format"] == {"type": "json_object"}
        if failure == "timeout":
            raise httpx.ReadTimeout("test timeout")
        if failure == "network":
            raise httpx.ConnectError("test network")
        return httpx.Response(status, request=httpx.Request("POST", url))

    monkeypatch.setattr("backend.ai.httpx.post", request)
    with TestClient(create_app(path, provider)) as client:
        draft = start(client, mode="interview")
        result = submit(client, draft, "interview", operation="reply", message="价格经验")
        assert result.status_code == (502 if status == 401 else status)
        assert result.json()["draft"]["experience"] is None
        assert "test-placeholder" not in result.text
        assert progress(client) == (False, [1, 1, 0])


def test_missing_configuration_has_manual_path(system, monkeypatch):
    _, _, path = system
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    with TestClient(create_app(path, DeepSeek(path.parent))) as client:
        assert client.get("/api/config").json()["model_configured"] is False
        assert client.post("/api/drafts", json={"scope": M1, "mode": "interview"}).status_code == 503
        assert confirm(client, start(client), record()).status_code == 201


def test_database_persistence_and_seed_idempotence(system):
    client, fake, path = system
    item = confirm(client, start(client), record()).json()
    assert initialize_demo(Database(path)) == 0
    with TestClient(create_app(path, fake)) as restarted:
        assert restarted.get("/api/regions/south/experiences/" + item["id"]).json()["id"] == item["id"]
        assert progress(restarted) == (False, [2, 2, 0])
        assert progress(restarted, "beijing") == (True, [2, 2, 1])


def test_concurrent_interview_blocks_repeat_submission(system):
    client, fake, _ = system
    active = start(client, mode="interview")
    entered, release = Event(), Event()
    response = []

    def complete(_messages):
        entered.set()
        assert release.wait(5)
        return json.dumps({"action": "ask", "question": "能说说具体的折扣吗？"})

    fake.complete = complete
    kwargs = {"operation": "reply", "message": "羽绒服调价。"}
    thread = Thread(target=lambda: response.append(submit(client, active, "interview", **kwargs)))
    thread.start()
    try:
        assert entered.wait(5)
        assert submit(client, active, "interview", **kwargs).status_code == 409
        assert client.get("/api/regions/south/progress").status_code == 200
    finally:
        release.set()
        thread.join(5)
    assert response[0].json()["questions"] == 1


def test_conflicting_prices_need_explicit_store_manager_correction(system):
    client, fake, _ = system
    first = "\u539a\u7fbd\u7ed2\u670d\u6253\u4e5d\u6298\u3002"
    second = "\u539a\u7fbd\u7ed2\u670d\u6253\u516b\u4e94\u6298\u3002"
    note = "\u7ecf\u6838\u5bf9\u539a\u7fbd\u7ed2\u670d\u6253\u516b\u4e94\u6298\u3002"
    ref = [{"turn": 1, "quote": first}]
    fake.responses = [{"action": "ask", "question": "\u6700\u7ec8\u5b9e\u65bd\u7684\u6298\u6263\u662f\u591a\u5c11\uff1f"},
                      extracted(record(action="\u5b89\u6392\u4fc3\u9500", discount_pct=90, evidence={
                          key: ref for key in ("title", "category", "action", "discount_pct")
                      }))]
    active = start(client, mode="interview")
    asking = submit(client, active, "interview", operation="reply", message=first).json()
    ready = submit(client, asking, "interview", operation="reply", message=second).json()
    assert ready["issues"]
    assert "outcome" in ready["missing_fields"]
    assert confirm(client, ready, ready["experience"]).status_code == 422
    updated = ready["experience"]
    updated["discount_pct"] = 85
    updated["evidence"]["discount_pct"] = [{"turn": 4, "quote": note}]
    updated["execution_status"] = "active"
    updated["strategy_type"] = "unit_discount"
    answer = submit(client, ready, "confirm", confirmed=True, experience=updated, note=note)
    assert answer.status_code == 201, answer.text
    assert answer.json()["experience"]["discount_pct"] == 85
