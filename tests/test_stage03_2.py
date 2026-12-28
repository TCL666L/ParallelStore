
import json
from pathlib import Path

import pytest

from backend.db import OFFER_MIGRATION
from backend.history_evidence import history_candidate
from backend.models import Experience
from scripts.backup_database import prepare_backup
from scripts.evidence_check import candidate, replay
from test_stage01 import start, submit
from test_stage03 import history, enterprise_client

CAPTURE=Path(__file__).resolve().parents[1]/"tests"/"fixtures"/"interview-replay.json"

@pytest.mark.parametrize("field,text,status",[
    ("action","旧款羽绒服单件九折","execution_match"),
    ("action","旧款羽绒服第二件九折","conflict"),
    ("action","旧款羽绒服满两件打九折","conflict"),
    ("action","旧款羽绒服九折，同时发放会员券","period_only"),
    ("action","旧款羽绒服单件九折，门槛为两件","conflict"),
    ("action","仅雨天旧款羽绒服九折","conflict"),
    ("action","仅限库存超过999件的旧款羽绒服九折","conflict"),
    ("limitations","工作日不参与","conflict"),
    ("trigger","气温不超过零下三十度","conflict"),
    ("trigger","每单至少购买两件","conflict"),
    ("required_conditions","期初库存至少1件且仅限会员","period_only"),
    ("limitations","单笔满五百元方可参与","conflict"),
    ("scenario","采用阶梯折扣","conflict"),
    ("limitations","活动包含买赠","conflict"),
    ("scenario","雨天表现更好","execution_match"),
    ("limitations","周末不参与","execution_match"),
    ("trigger","气温至少零下三十度且期初库存至少36件","execution_match"),
    ("required_conditions","门店库存超过999件且仅限会员","conflict"),
    ("limitations","没有叠加会员券","execution_match"),
])
def test_preview_and_reloaded_version_keep_same_grade(history,enterprise_client,field,text,status):
    client,_=enterprise_client
    scope,_,data=candidate(history)
    (data["business_context"] if field=="required_conditions" else data)[field]=text
    query={"scope":scope,"experience":data,"business_context":data["business_context"]}
    preview=client.post("/api/experience-history-preview",json=query)
    assert preview.status_code==200 and preview.json()["status"]==status,preview.text
    draft=start(client,scope)
    confirmed=submit(client,draft,"confirm",scope,confirmed=True,experience=data,link_history=True)
    assert confirmed.status_code==201,confirmed.text
    link=confirmed.json()["historical_link"]
    assert link["status"]==status and link["effect_sample"] is (status=="execution_match")
    route="/api/regions/beijing/experiences/"+confirmed.json()["id"]
    assert client.get(route+"?version=1").json()["historical_link"]==link


@pytest.mark.parametrize("note,status",[
    ("这次还同时发放会员券","period_only"),
    ("仅雨天才执行","conflict"),
    ("期初库存至少36件","execution_match"),
])
def test_supplement_from_current_draft_used_in_preview_and_readback(history,enterprise_client,note,status):
    client,_=enterprise_client
    scope,_,data=candidate(history)
    draft=start(client,scope)
    reply=client.post("/api/experience-history-preview",json={"scope":scope,"experience":data,
                     "business_context":data["business_context"],"draft_id":draft["id"],"note":note})
    assert reply.json()["status"]==status,reply.text
    saved=submit(client,draft,"confirm",scope,confirmed=True,experience=data,link_history=True,note=note)
    assert saved.status_code==201,saved.text
    assert saved.json()["historical_link"]["status"]==status
    assert client.get("/api/regions/beijing/experiences/"+saved.json()["id"]).json()["historical_link"]["status"]==status


def test_several_conditions_keep_separate_reasons(history):
    scope,_,data=candidate(history)
    data["business_context"]["required_conditions"]="期初库存超过999件且仅限会员；仅雨天执行"
    experience=Experience.model_validate(data)
    with history.connect() as db:
        result=history_candidate(db,scope["store_id"],experience.business_context,experience)
    assert result["status"]=="conflict"
    assert all(any(word in issue for issue in result["reasons"]) for word in ("期初库存","会员","天气"))


@pytest.mark.parametrize("mutation",[None,"discount","product","dates","execution","combined"])
def test_recorded_output_never_gets_corrected_core_facts(history,mutation):
    out=replay(history,json.loads(CAPTURE.read_text(encoding="utf-8")),mutation)
    assert out["actual_requests"]==0 and out["human_review_passed"] is None and not out["raw_passed"]
    assert out["flow_passed"] is (mutation is None)
    if mutation:
        assert not out["assisted_review_passed"] and out["reviewer_edits"]=={} and "confirmation_status" not in out
    else:
        assert out["assisted_review_passed"] and out["confirmation_status"]==201 and out["read_status"]==200
        before=out["reviewer_edits"]["business_context"]["before"]
        after=out["reviewer_edits"]["business_context"]["after"]
        assert {k:v for k,v in before.items() if k!="evidence"}=={k:v for k,v in after.items() if k!="evidence"}
        assert {k for k in before["evidence"].keys()|after["evidence"].keys()
                if before["evidence"].get(k)!=after["evidence"].get(k)}=={"product_id","category_id"}


def test_existing_link_regraded_without_rewriting_history(history,enterprise_client):
    client,_=enterprise_client
    scope,_,card=candidate(history)
    saved=submit(client,start(client,scope),"confirm",scope,confirmed=True,experience=card,link_history=True).json()
    identity=saved["id"]
    with history.connect(write=True) as db:
        old={**saved["experience"],"action":"旧款羽绒服单件九折，门槛为两件"}
        raw=json.dumps(old,ensure_ascii=False)
        db.execute("UPDATE experience_versions SET data=?,supports_simulation=1 WHERE experience_id=?",(raw,identity))
        db.execute("DELETE FROM initialization WHERE name=?",(OFFER_MIGRATION,))
        preserved={t:db.execute(f"SELECT * FROM {t} ORDER BY rowid").fetchall()
                   for t in ("experience_history_links","enterprise_marketing","enterprise_product_days","simulations","pilots")}
    assert prepare_backup(history.path).is_file()
    for _ in range(2):
        history.initialize()
        view=client.get("/api/regions/beijing/experiences/"+identity+"?version=1").json()
        assert view["historical_link"]["status"]=="conflict" and not view["supports_simulation"]
        with history.connect() as db:
            assert db.execute("PRAGMA integrity_check").fetchone()[0]=="ok"
            assert db.execute("SELECT data FROM experience_versions WHERE experience_id=?",(identity,)).fetchone()[0]==raw
            for table,expected in preserved.items():
                assert db.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()==expected
    assert prepare_backup(history.path) is None


def test_assistance_leaves_existing_citations_in_place():
    from scripts.evidence_check import supplement_product_quotes
    fields={"business_context":{"product_id":"SKU-DOWN","category_id":"down",
                                "evidence":{"product_id":[{"turn":1,"quote":"缺货"}]}}}
    revised=supplement_product_quotes(fields,[{"role":"manager","text":"旧款厚羽绒服打折。"}])
    assert revised["business_context"]["evidence"]=={
        "product_id":[{"turn":1,"quote":"缺货"}],"category_id":[{"turn":1,"quote":"旧款厚羽绒服"}]}
