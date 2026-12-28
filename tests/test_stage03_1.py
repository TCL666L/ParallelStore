
import json
import sqlite3
from datetime import date

import pytest
from fastapi.testclient import TestClient

from backend.app import create_app
from backend.db import BINDING_MIGRATION, Database
from backend.experience_context import verify_context
from backend.history_evidence import history_candidate
from backend.models import BusinessContext, Experience
from scripts.backup_database import prepare_backup
from scripts.enterprise_check import check_statistics, new_database
from scripts.evidence_check import candidate, conflict_case
from test_stage01 import BJ, M1, FakeModel, extracted, start, submit
from test_stage02 import REGIONAL, operation, pilot
from test_stage03 import enterprise_client, history


@pytest.mark.parametrize("text,field,value,quote,weather", [
    ("不在雨天执行","weather","rain","雨天",None),
    ("下雨不安排活动","weather","rain","下雨",None),
    ("晴天效果更好，库存必须超过一百件","weather_requirement","required","库存必须超过一百件","sunny"),
    ("晴天较好，且门店必须至少有100件","weather_requirement","required","晴天较好","sunny"),
    ("气温不超过15度才适用","min_temperature",15,"15度",None),
    ("气温不得低于十五度","max_temperature",15,"气温不得低于十五度",None),
    ("气温无需限制低于15度","max_temperature",15,"低于15度",None),
    ("最高十度，最低零下三度","min_temperature",10,"十度",None),
    ("额外成本80元，售价199元","extra_cost",199,"额外成本80元，售价199元",None),
    ("活动费用八十元，原价是399元","extra_cost",399,"原价是399元",None),
    ("没有叠加其他活动","combined_marketing",True,"叠加其他活动",None),
    ("没叠加会员券","combined_marketing",True,"叠加会员券",None),
    ("计划叠加会员券","combined_marketing",True,"叠加会员券",None),
    ("我们不在夏季执行","season","summer","夏季",None),
    ("不面向学生","audience","学生","学生",None),
    ("不需要库存超过一百件","inventory_condition","库存超过一百件","库存超过一百件",None),
    ("期初库存至少一百件","inventory_condition","库存至少一百件","一百件",None),
    ("原定2026年12月1日至2026年12月3日","executed_to","2026-12-03","2026年12月3日",None),
    ("我们不销售牛仔裤","category_id","denim","牛仔裤",None),
    ("周末不参加促销","day_type","weekend","周末",None),
])
def test_scope_of_quote_cannot_change_meaning(text, field, value, quote, weather):
    data = {field:value, "evidence":{field:[{"turn":1,"quote":quote}]}}
    if weather:
        data["weather"] = weather
        data["evidence"]["weather"] = [{"turn":1,"quote":"晴天"}]
    issues = verify_context(BusinessContext.model_validate(data), [{"role":"manager","text":text}], True)
    assert issues


@pytest.mark.parametrize("text,context,quotes", [
    ("雨天可按正常陈列执行", {"weather":"rain"}, {"weather":"雨天"}),
    ("只有晴天才执行", {"weather":"sunny","weather_requirement":"required"}, {}),
    ("晴天效果更好，库存必须超过一百件", {"weather":"sunny","weather_requirement":"preference"}, {}),
    ("气温不超过15度才适用", {"max_temperature":15}, {}),
    ("温度介于零下五度和十五度之间", {"min_temperature":-5,"max_temperature":15}, {}),
    ("气温不得低于零下两度", {"min_temperature":-2}, {}),
    ("气温为十五摄氏度以下", {"max_temperature":15}, {}),
    ("额外营销成本八十元，售价199元", {"extra_cost":80}, {"extra_cost":"八十元"}),
    ("没有叠加其他活动", {"combined_marketing":False}, {"combined_marketing":"叠加其他活动"}),
    ("本次同时发放会员优惠券", {"combined_marketing":True}, {}),
    ("面向通勤客，北方办公商圈执行", {"audience":"通勤客","district":"办公商圈"}, {}),
    ("羽绒外套参与活动，牛仔裤不参加", {"product_id":"SKU-DOWN","category_id":"down",
                                          "exclusions":"牛仔裤不参加"}, {}),
    ("冬季仅在工作日执行", {"season":"winter","day_type":"workday"}, {}),
    ("实际执行从2026年12月1日至2026年12月3日", {"executed_from":"2026-12-01","executed_to":"2026-12-03"}, {}),
    ("库存至少100件才开始", {"inventory_condition":"库存至少100件"}, {}),
])
def test_supported_equivalent_conditions(text, context, quotes):
    proof = {key:[{"turn":1,"quote":quotes.get(key,text)}] for key in context}
    values = BusinessContext.model_validate({**context,"evidence":proof})
    assert not verify_context(values,[{"role":"manager","text":text}],True)


@pytest.mark.parametrize("turn,as_claimed,accepted", [(1,80,False),(3,100,True),(3,80,False)])
def test_latest_explicit_correction_supersedes_old_cost(turn, as_claimed, accepted):
    sources = [{"role":"manager","text":"额外成本80元。"},{"role":"assistant","text":"成本确认了吗？"},
               {"role":"manager","text":"更正为额外成本100元，售价199元。"}]
    quote = "额外成本80元" if turn==1 else "额外成本100元"
    value = BusinessContext(extra_cost=as_claimed,evidence={"extra_cost":[{"turn":turn,"quote":quote}]})
    assert (not verify_context(value,sources,True)) is accepted


def test_ungrounded_optional_ai_value_can_be_removed_then_confirmed(enterprise_client):
    client, model = enterprise_client
    source = "轻薄外套用于入口陈列。不在雨天执行。"
    proof = [{"turn":1,"quote":"轻薄外套用于入口陈列"}]
    card = {"title":"轻薄外套陈列","category":"商品陈列","product":"轻薄外套","action":"轻薄外套用于入口陈列",
            "evidence":{key:proof for key in ("title","category","product","action")},
            "business_context":{"weather":"rain","evidence":{"weather":[{"turn":1,"quote":"雨天"}]}}}
    model.responses = [extracted(card)]
    draft = submit(client,start(client,M1,mode="interview"),"interview",M1,operation="reply",message=source).json()
    assert any("天气" in issue for issue in draft["issues"])
    assert submit(client,draft,"confirm",M1,confirmed=True,experience=card).status_code == 422
    card["business_context"] = None
    saved = submit(client,draft,"confirm",M1,confirmed=True,experience=card)
    assert saved.status_code == 201 and saved.json()["verification"] == "待验证"


def with_positive(database):
    return candidate(database)


def change(client,scope,card,**payload):
    return submit(client,start(client,scope),"confirm",scope,confirmed=True,experience=card,**payload)


@pytest.mark.parametrize("description,action,sku,kind,status,linkable", [
    ("羽绒服","给羽绒服打九折","SKU-DENIM","denim",422,False),
    ("羽绒服","给牛仔裤打九折","SKU-DOWN","down",422,False),
    ("旧款羽绒外套","外套统一九折","SKU-DOWN","down",201,True),
    ("外套","旧款厚羽绒服九折","SKU-DOWN","down",201,True),
    ("外套","旧款外套九折","SKU-DOWN","down",201,False),
    ("选定款式","打九折","SKU-DOWN","down",201,False),
    ("羽绒服","旧款羽绒服九折","SKU-DOWN","denim",422,False),
])
def test_product_binding_controls_both_storage_and_history(history, enterprise_client, description, action, sku, kind, status, linkable):
    client, _ = enterprise_client
    scope, _, card = with_positive(history)
    card.update(product=description, action=action)
    card["business_context"].update(product_id=sku, category_id=kind)
    preview = client.post("/api/experience-history-preview",json={"scope":scope,"business_context":card["business_context"],"experience":card})
    assert preview.status_code == 200 and preview.json()["can_link"] is linkable
    response = change(client,scope,card,link_history=linkable)
    assert response.status_code == status, response.text
    if status==201:
        assert bool(response.json()["historical_link"]) is linkable
        if not linkable:
            assert change(client,scope,card,link_history=True).status_code == 422
    else:
        assert preview.json()["status"]=="conflict" and "标准" in response.json()["detail"]


def test_binding_check_also_applies_to_ai_and_edited_version(history, enterprise_client):
    client, model = enterprise_client
    scope, _, card = with_positive(history)
    created = change(client,scope,card)
    identifier = created.json()["id"]
    amended = client.post(f"/api/experiences/{identifier}/edit",json=scope).json()
    mismatch = {**card,"business_context":{**card["business_context"],"product_id":"SKU-DENIM","category_id":"denim"}}
    response = submit(client,amended,"confirm",scope,confirmed=True,experience=mismatch)
    assert response.status_code == 422
    assert client.get(f"/api/regions/beijing/experiences/{identifier}").json()["version"] == 1
    assert submit(client,amended,"cancel",scope).is_success
    model.responses = [extracted(mismatch)]
    ai = submit(client,start(client,scope,"interview"),"interview",scope,operation="reply",message="羽绒服打九折").json()
    assert any("与所选标准商品或品类" in issue for issue in ai["issues"])
    assert submit(client,ai,"confirm",scope,confirmed=True,experience=mismatch).status_code == 422


def test_four_history_statuses_keep_distinct_hypothetical_and_sample_flags(history, enterprise_client):
    client, _ = enterprise_client
    scope, activity, positive = with_positive(history)
    saved = change(client,scope,positive,link_history=True).json()
    link = saved["historical_link"]
    assert (link["status"],link["effect_sample"],saved["verification"]) == ("execution_match",True,"待验证")
    assert activity["id"] in link["evidence"]["implemented_ids"]
    assert link["evidence"]["covered_days"]==link["evidence"]["price_days_checked"]==3
    failed = conflict_case(client,history,scope)
    assert failed["assessment"]["status"]=="conflict" and not failed["assessment"]["effect_sample"]
    assert [row["price_cents"] for row in failed["source_rows"]] == [39900,39900,39900]
    assert failed["source_rows"][-1]["weather"] == "多云"
    common = {"product_id":"SKU-DOWN","category_id":"down","executed_from":"2026-12-20","executed_to":"2026-12-22"}
    matched_history = {**positive,"business_context":common,"discount_pct":None,"execution_status":"unknown"}
    concurrent = change(client,scope,matched_history,link_history=True).json()
    assert concurrent["historical_link"]["status"]=="period_only" and not concurrent["historical_link"]["effect_sample"]
    missing = {**positive,"business_context":{**common,"executed_from":"2024-12-22","executed_to":"2024-12-25"}}
    no_history = change(client,scope,missing).json()
    assert no_history["history_review"]["status"]=="no_history" and not no_history["history_review"]["can_link"]
    assert change(client,scope,missing,link_history=True).status_code == 422


def test_controls_combination_and_incomplete_coverage(history):
    with history.connect() as db:
        a = db.execute("""SELECT * FROM enterprise_marketing WHERE strategy_id='SYN-DOWN-90'
                       AND implemented=0 ORDER BY starts_on LIMIT 1""").fetchone()
        b = db.execute("""SELECT * FROM enterprise_marketing WHERE strategy_id='SYN-DOWN-90'
                       AND implemented=1 AND concurrent=1 ORDER BY starts_on LIMIT 1""").fetchone()
        for entry, combination, key in ((a,False,"control_ids"),(b,True,"concurrent_ids"),(b,False,"concurrent_ids")):
            card = Experience(title="旧款羽绒服九折",category="价格促销",product="羽绒服",action="羽绒服打九折",
                              strategy_type="unit_discount",execution_status="active",discount_pct=90,
                              business_context={"product_id":"SKU-DOWN","executed_from":entry["starts_on"],
                                                "executed_to":entry["ends_on"],"combined_marketing":combination})
            actual = history_candidate(db,entry["store_id"],card.business_context,card)
            assert entry["id"] in actual["evidence"][key] and not actual["effect_sample"]
            assert actual["status"] == ("period_only" if combination else "conflict")
        scope, _, data = with_positive(history)
        incomplete = Experience.model_validate({**data,"business_context":{"product_id":"SKU-DOWN",
                                      "executed_from":"2025-12-24","executed_to":"2025-12-30"}})
        result = history_candidate(db,scope["store_id"],incomplete.business_context,incomplete)
        assert result["days"] < result["requested_days"] and not result["effect_sample"] and not result["can_link"]


@pytest.mark.parametrize("permission", [None,False,"omitted",True])
def test_each_version_requires_explicit_approval_and_asof_history_persists(history, enterprise_client, permission):
    client, _ = enterprise_client
    scope, _, card = with_positive(history)
    old = change(client,scope,card,allow_share=True,link_history=True).json()
    identifier = old["id"]
    outsider = {"region":"east","store_id":"ec-xujiahui","manager_id":"m-shennan","role":"regional"}
    updated = client.post(f"/api/experiences/{identifier}/edit",json=scope).json()
    assert updated["allow_share"] is False
    kwargs = {} if permission=="omitted" else {"allow_share":permission}
    latest = submit(client,updated,"confirm",scope,confirmed=True,experience=card,**kwargs).json()
    assert latest["version"]==2 and latest["allow_share"] is (permission is True)
    with history.connect(write=True) as db:
        db.execute("UPDATE experience_versions SET updated_at='2026-12-01T00:00:00Z' WHERE experience_id=? AND version=1",(identifier,))
        db.execute("UPDATE experience_versions SET updated_at='2026-12-04T00:00:00Z' WHERE experience_id=? AND version=2",(identifier,))
        db.execute("UPDATE experience_sharing SET approved_at='2026-12-02T18:00:00Z' WHERE experience_id=? AND version=1",(identifier,))
    def visible(**kwargs):
        return [row for row in client.post("/api/shared-strategies",json={"scope":outsider,**kwargs}).json() if row["id"]==identifier]
    assert [row["version"] for row in visible()] == ([2] if permission is True else [])
    assert not visible(as_of="2026-12-02")
    assert [row["version"] for row in visible(as_of="2026-12-03")] == [1]
    assert not visible(as_of="2026-12-04")
    past = client.get(f"/api/regions/beijing/experiences/{identifier}?version=1").json()
    assert past["allow_share"] and past["historical_link"]["status"]=="execution_match"
    assert not {"transcript","historical_link","history_review","evidence","outcome"} & visible(as_of="2026-12-03")[0].keys()


def test_upgrade_recalculates_only_eligibility_without_rewriting_versions_or_simulations(history, enterprise_client):
    client, _ = enterprise_client
    scope, _, card = with_positive(history)
    item = change(client,scope,card,link_history=True).json()
    sim = operation(client,"save").json()["id"]
    assert pilot(client,sim).is_success
    table_names = ("experiences","experience_history_links","simulations","pilots","enterprise_marketing")
    with history.connect(write=True) as db:
        db.execute("DELETE FROM initialization WHERE name=?",(BINDING_MIGRATION,))
        bad = {**item["experience"],"business_context":{**item["experience"]["business_context"],
                                                      "product_id":"SKU-DENIM","category_id":"denim"}}
        original = json.dumps(bad,ensure_ascii=False)
        db.execute("UPDATE experience_versions SET data=?,supports_simulation=1 WHERE experience_id=?",(original,item["id"]))
        before = {name:db.execute(f"SELECT * FROM {name} ORDER BY rowid").fetchall() for name in table_names}
    backup = prepare_backup(history.path)
    assert backup.is_file()
    for _ in range(2):
        history.initialize()
        with history.connect() as db:
            assert db.execute("PRAGMA integrity_check").fetchone()[0]=="ok"
            row = db.execute("SELECT data,supports_simulation FROM experience_versions WHERE experience_id=?",(item["id"],)).fetchone()
            assert tuple(row)==(original,0)
            for name, values in before.items():
                assert db.execute(f"SELECT * FROM {name} ORDER BY rowid").fetchall()==values
    assert prepare_backup(history.path) is None
    assert client.get("/api/regions/beijing/simulations/"+sim).json()["result"]["stores"][1]["gross_profit"]==3600


def test_independent_stats_all_stores_and_ranges(history):
    report = check_statistics(history)
    assert len(report["profiles"])==24 and report["counts"]["product_days"]==13140



def test_model_optional_state_quotes_are_checked_and_do_not_replace_canonical_evidence():
    from backend.ai import run_interview
    source = "我给旧款厚羽绒服打九折，已经执行。"
    transcript = [{"role":"manager","text":source}]
    proof = [{"turn":1,"quote":source}]
    card = {"title":"羽绒服折扣","category":"价格促销","product":"羽绒服","action":source,
            "discount_pct":90,"execution_status":"active","strategy_type":"unit_discount",
            "evidence":{key:proof for key in ("title","category","product","action","discount_pct","execution_status","strategy_type")}}
    model = FakeModel()
    model.responses = [extracted(card)]
    reply,issues = run_interview(model,transcript,0)
    assert not issues and "execution_status" not in reply.experience.evidence
    assert "discount_pct" in reply.experience.evidence and reply.experience.execution_status=="active"
    card["evidence"]["execution_status"] = [{"turn":1,"quote":"店长从未说过这句话"}]
    model.responses = [extracted(card)]
    _,issues = run_interview(model,transcript,0)
    assert any("补充引文无对应" in issue for issue in issues)
