
import json

import pytest

from backend.experience_context import verify_context
from backend.history_evidence import history_candidate
from backend.models import BusinessContext, Experience
from scripts.evidence_check import candidate
from test_stage01 import start, submit
from test_stage03 import history, enterprise_client


@pytest.mark.parametrize("text,required,excluded",[
    ("工作日","execution_match","conflict"), ("周末","conflict","execution_match"),
    ("库存超过30件","execution_match","conflict"), ("库存超过999件","conflict","execution_match"),
    ("气温低于10度","execution_match","conflict"), ("气温低于零下三十度","conflict","execution_match"),
    ("工作日不参与","conflict","conflict"), ("周末不参与","execution_match","execution_match"),
    ("雨天","conflict","conflict"), ("多云","conflict","execution_match"),
    ("秋季","conflict","conflict"), ("夏季","conflict","execution_match"),
    ("节假日","conflict","execution_match"), ("旧款","execution_match","conflict"),
    ("新品","conflict","execution_match"), ("断码","conflict","execution_match"),
])
def test_policy_fields_keep_their_own_direction(history,text,required,excluded):
    scope,_,card=candidate(history)
    for field,status in (("required_conditions",required),("exclusions",excluded)):
        item=Experience.model_validate({**card,"business_context":{**card["business_context"],field:text}})
        with history.connect() as db:
            result=history_candidate(db,scope["store_id"],item.business_context,item)
        assert result["status"]==status,result["reasons"]
        assert result["effect_sample"] is (status=="execution_match")


@pytest.mark.parametrize("field,text,status",[
    ("action","限会员","period_only"),("action","限晴天","conflict"),("trigger","只限周末","conflict"),
    ("trigger","周末执行","conflict"),("action","不限天气","execution_match"),
    ("action","不限会员","execution_match"),("action","晴天效果更好","execution_match"),
    ("trigger","建议周末开展","execution_match"),("action","会员方可参与","period_only"),
    ("preferences","只限周末及库存超过999件","execution_match"),
    ("required_conditions","库存超过30件且仅限会员","period_only"),
    ("exclusions","周末且气温低于10度","conflict"),
    ("exclusions","库存超过999件不参与","execution_match"),
    ("exclusions","库存超过30件不参与","conflict"),
])
def test_explicit_limitation_or_preference(history,field,text,status):
    scope,_,card=candidate(history)
    if field in ("preferences","required_conditions","exclusions"):
        card["business_context"][field]=text
    else:
        card[field]="给旧款羽绒服打九折，"+text if field=="action" else text
    experience=Experience.model_validate(card)
    with history.connect() as db:
        result=history_candidate(db,scope["store_id"],experience.business_context,experience)
    assert result["status"]==status,result["reasons"]


@pytest.mark.parametrize("required,excluded",[
    ("工作日","工作日"),("库存超过30件","库存超过20件"),("气温低于10度","气温低于11度"),
    ("雨天","雨天不参与"),("旧款","旧款"),
])
def test_contradictory_conditions_report_explicit_review(history,required,excluded):
    scope,_,card=candidate(history)
    card["business_context"].update(required_conditions=required,exclusions=excluded)
    e=Experience.model_validate(card)
    with history.connect() as db:
        result=history_candidate(db,scope["store_id"],e.business_context,e)
    assert result["status"]=="conflict" and not result["effect_sample"]
    assert any("相互矛盾" in reason for reason in result["reasons"])


def test_citation_can_name_excluded_value_without_repeating_negative():
    source=[{"role":"manager","text":"工作日不参与。"}]
    value=BusinessContext(exclusions="工作日",evidence={"exclusions":[{"turn":1,"quote":"工作日"}]})
    assert verify_context(value,source,True)==[]
    assert verify_context(value,[{"role":"manager","text":"工作日执行。"}],True)


def test_exclusion_and_source_survive_preview_confirm_current_and_history(history,enterprise_client):
    client,_=enterprise_client
    scope,_,card=candidate(history)
    card["business_context"]["exclusions"]="工作日"
    draft=start(client,scope)
    preview=client.post("/api/experience-history-preview",json={
        "scope":scope,"draft_id":draft["id"],"experience":card,"business_context":card["business_context"]})
    saved=submit(client,draft,"confirm",scope,confirmed=True,experience=card,link_history=True)
    assert saved.status_code==201,saved.text
    link=saved.json()["historical_link"]
    assert link==preview.json() and link["status"]=="conflict"
    assert any("明确排除" in reason for reason in link["reasons"])
    route="/api/regions/beijing/experiences/"+saved.json()["id"]
    edit=client.post("/api/experiences/"+saved.json()["id"]+"/edit",json=scope).json()
    card["business_context"]["exclusions"]="周末"
    assert submit(client,edit,"confirm",scope,confirmed=True,experience=card,link_history=True).status_code==201
    with history.connect() as db:
        originals=db.execute("SELECT data,transcript FROM experience_versions ORDER BY rowid").fetchall()
    history.initialize()
    assert client.get(route).json()["historical_link"]["status"]=="execution_match"
    assert client.get(route+"?version=1").json()["historical_link"]==link
    with history.connect() as db:
        assert db.execute("SELECT data,transcript FROM experience_versions ORDER BY rowid").fetchall()==originals
