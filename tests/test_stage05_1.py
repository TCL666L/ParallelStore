
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import date

import pytest

from backend.db import insert_version
from backend.models import Experience
from backend.pilot_adoption import bind_activity
from test_stage05 import (TODAY, TRENCH, URL, WANGJING, XIDAN, XUJIAHUI, connection05, create,
                          review, save, template05)


def registered(client):
    response=create(client,XUJIAHUI,"2026-04-01","2026-04-01","2026-04-03","ec-hubin")
    assert response.status_code==201,response.text
    return response.json()["id"]


def verify(client,key,actor=XUJIAHUI):
    response=client.post(f"{URL}/{key}/verify",json=actor)
    assert response.status_code==200,response.text
    return response.json()


def award(client,key):
    return client.post(f"{URL}/{key}/nominate",json=XUJIAHUI)


def new_card(db,identity,region,store,manager,version_effective):
    card=Experience(title="历史认领反向核验",category="价格促销",product="通勤风衣",action="通勤风衣每件减三十元",
                    strategy_type="unit_markdown",markdown_amount=30,execution_status="active",
                    business_context={"goal":"inventory","product_id":"SKU-TRENCH","category_id":"trench"})
    db.execute("INSERT INTO experiences VALUES (?,?,?,?,1,1,?)",(identity,region,store,manager,version_effective))
    insert_version(db,identity,1,card,[],"manual",version_effective)
    return card


def manual_plan(client,actor,strategy):
    payload={"goal":"inventory","parameters":{"product":"通勤风衣","days":3,"original_price":299,
          "unit_cost":166,"stock":100,"baseline_sales":50},"strategies":[{"experience_id":strategy,"version":1,"uplift":20}]}
    response=client.post("/api/operations/save",json={"scope":actor,"simulation":payload})
    assert response.status_code==200,response.text
    data=response.json()
    return {"kind":"manual","run_id":data["id"],"target_store":actor["store_id"],
            "strategy_key":next(row["key"] for row in data["result"]["stores"] if row["source"])}


def test_later_manager_experience_cannot_claim_an_old_activity(connection05):
    client,database=connection05
    with database.connect(write=True) as db:
        new_card(db,"PS-LATER","east","ec-hubin","m-yuyun","2026-12-27T16:30:00+00:00")
    manual=manual_plan(client,XUJIAHUI,"PS-LATER")
    request=create(client,XUJIAHUI,"2026-12-28","2026-04-01","2026-04-03","ec-hubin",source=manual)
    assert request.status_code==422 and "版本的生效日期" in request.text


@pytest.mark.parametrize("kind",["manual","smart"])
def test_snapshot_kinds_enforce_actual_version_date_at_beijing_midnight(connection05,kind):
    client,database=connection05
    with database.connect(write=True) as db:
        card=new_card(db,"PS-VERSION-TIME","beijing","bj-xidan","m-linqiao","2026-03-01T04:00:00+00:00")
        insert_version(db,"PS-VERSION-TIME",2,card,[],"manual","2026-04-01T16:01:00+00:00")
        db.execute("UPDATE experiences SET current_version=2 WHERE id='PS-VERSION-TIME'")
    if kind=="manual":
        payload={"goal":"inventory","parameters":{"product":"通勤风衣","days":3,"original_price":299,
          "unit_cost":166,"stock":100,"baseline_sales":50},"strategies":[{"experience_id":"PS-VERSION-TIME","version":2,"uplift":20}]}
        saved=client.post("/api/operations/save",json={"scope":XIDAN,"simulation":payload})
        assert saved.status_code==200
        data=saved.json()
        source={"kind":"manual","run_id":data["id"],"target_store":"bj-xidan",
                "strategy_key":next(row["key"] for row in data["result"]["stores"] if row["source"])}
    else:
        form={"scope":XIDAN,"target_store":"bj-xidan"}
        run=client.post("/api/smart/run",json={**form,"strategy_id":"PS-VERSION-TIME","version":2,
                                               "mode":"replay","day":"2026-12-26"}).json()
        assert run["decision"]=="trial"
        assert client.post("/api/smart/"+run["id"]+"/save",json=form).status_code==200
        source={"kind":"smart","run_id":run["id"]}
    response=create(client,XIDAN,"2026-12-26","2026-04-01","2026-04-03","bj-wangjing",source=source)
    assert response.status_code==422 and "生效日期" in response.text


def test_cross_region_authorization_time_expressed_in_beijing(connection05):
    client,database=connection05
    with database.connect(write=True) as db:
        db.execute("UPDATE experience_sharing SET approved_at='2026-04-01T16:02:00+00:00' WHERE experience_id=?",(TRENCH,))
    source=save(client,XUJIAHUI,"2026-09-16")
    denied=create(client,XUJIAHUI,"2026-09-16","2026-04-01","2026-04-03","ec-hubin",source=source)
    assert denied.status_code==422 and "跨区授权日期" in denied.text


def test_retrospective_archive_with_identical_discount_is_not_contribution(connection05):
    client,database=connection05
    with database.connect(write=True) as db:
        db.execute("DELETE FROM pilot_adoptions WHERE store_id='ec-xujiahui' AND start='2026-04-01'")
    key=registered(client)
    output=verify(client,key)
    assert output["validation"]["effect"]["net_cents"]==200200
    assert output["validation"]["attribution"]=="unproven" and not output["adoption_recorded"]
    assert review(client,key,XUJIAHUI,"effective").status_code==422
    assert review(client,key,XUJIAHUI,"insufficient").status_code==200
    assert award(client,key).status_code==422
    reliability=client.get("/api/regions/beijing/experiences/"+TRENCH).json()["reliability"]
    assert reliability["effective"]==0 and reliability["success_rate"] is None and reliability["net_cents"]==0


def test_single_activity_protected_even_when_existing_legacy_nomination_is_migrated(connection05):
    client,database=connection05
    key=registered(client)
    verification=verify(client,key)["validation"]
    assert verification["attribution"]=="confirmed"
    # 旧版可能已有提名，迁移时必须抢占同一活动的唯一归属，否则新记录可以二次提名。
    assert review(client,key,XUJIAHUI,"effective").status_code==200
    assert award(client,key).status_code==200
    with database.connect(write=True) as db:
        db.execute("DELETE FROM pilot_activity_claims WHERE pilot_id=?",(key,))
        from backend.pilot_adoption import retain_legacy_claims
        retain_legacy_claims(db)
        retain_legacy_claims(db)
        assert db.execute("SELECT count(*) FROM pilot_activity_claims").fetchone()[0]==1
        assert bind_activity(db,{"id":"other-experience-version","adoption_id":"other"},verification,TODAY.isoformat())=="conflict"
        new_card(db,"PS-SECOND-CLAIM","east","ec-hubin","m-yuyun","2026-03-01T04:00:00+00:00")
    second=manual_plan(client,XUJIAHUI,"PS-SECOND-CLAIM")
    assert create(client,XUJIAHUI,"2026-04-01","2026-04-01","2026-04-03","ec-hubin",source=second).status_code==409


@pytest.mark.parametrize("first,last,cost,days",[
    ("01","02",None,2),("02","02",None,1),("02","03",0,2),
])
def test_activity_subwindows_have_analytical_effect_without_reward(connection05,first,last,cost,days):
    client,_=connection05
    trial=create(client,XUJIAHUI,"2026-04-01","2026-04-"+first,"2026-04-"+last,"ec-hubin",extra_cost=cost)
    assert trial.status_code==201
    key=trial.json()["id"]
    data=verify(client,key)["validation"]
    assert data["activity"]=="SYN-TRENCH-30-2-1-2" and len(data["trial_days"])==days
    assert data["activity_period"]==["2026-04-01","2026-04-03"] and not data["coverage_complete"]
    assert data["effect"] and data["effect"]["extra_cents"] is None and data["effect"]["net_cents"] is None
    assert review(client,key,XUJIAHUI,"effective").status_code==422
    assert award(client,key).status_code==422


def test_cost_and_concurrent_activity_correction_rejects_stale_review(connection05):
    client,database=connection05
    key=registered(client)
    assert verify(client,key)["validation"]["effect"]["net_cents"]==200200
    with database.connect(write=True) as db:
        db.execute("UPDATE enterprise_marketing SET extra_cost_cents=500000,concurrent=1 WHERE id='SYN-TRENCH-30-2-1-2'")
    stale=review(client,key,XUJIAHUI,"effective")
    assert stale.status_code==409 and "重新验证" in stale.text
    new=verify(client,key)
    assert new["validation"]["evidence"]=="insufficient" and new["history_count"]==1
    assert review(client,key,XUJIAHUI,"insufficient").status_code==200
    assert award(client,key).status_code==422


@pytest.mark.parametrize("edit",[
    "UPDATE enterprise_marketing SET extra_cost_cents=500000 WHERE id='SYN-TRENCH-30-2-1-2'",
    "UPDATE enterprise_product_days SET units=units+1,closing=closing-1 WHERE store_id='ec-xujiahui' AND product_id='SKU-TRENCH' AND day='2026-04-02'",
    "UPDATE enterprise_product_days SET returns=returns+1,closing=closing+1 WHERE store_id='ec-xujiahui' AND product_id='SKU-TRENCH' AND day='2026-04-02'",
    "UPDATE enterprise_marketing SET concurrent=1 WHERE id='SYN-TRENCH-30-2-1-2'",
    "UPDATE enterprise_product_days SET price_cents=price_cents-1 WHERE store_id='ec-hubin' AND product_id='SKU-TRENCH' AND day='2026-04-02'",
    "UPDATE enterprise_product_days SET cost_cents=cost_cents+50 WHERE store_id='ec-xujiahui' AND product_id='SKU-TRENCH' AND day='2026-04-02'",
    "UPDATE enterprise_product_days SET opening=opening+1,closing=closing+1 WHERE store_id='ec-xujiahui' AND product_id='SKU-TRENCH' AND day='2026-04-02'",
])
def test_first_nomination_rechecks_confirmed_ledger_inputs(connection05,edit):
    client,database=connection05
    key=registered(client)
    verify(client,key)
    assert review(client,key,XUJIAHUI,"effective").status_code==200
    with database.connect(write=True) as db:
        db.execute(edit)
    denied=award(client,key)
    assert denied.status_code==409 and "重新验证" in denied.text
    with database.connect() as db:
        assert db.execute("SELECT count(*) FROM pilot_nominations").fetchone()[0]==0


def test_revalidation_archives_prior_review_and_requires_a_fresh_decision(connection05):
    client,database=connection05
    key=registered(client)
    verify(client,key)
    assert review(client,key,XUJIAHUI,"effective").status_code==200
    with database.connect(write=True) as db:
        original=db.execute("SELECT validation,review_note,reviewed_by FROM verified_pilots WHERE id=?",(key,)).fetchone()
        db.execute("UPDATE enterprise_marketing SET extra_cost_cents=500000 WHERE id='SYN-TRENCH-30-2-1-2'")
    assert award(client,key).status_code==409
    updated=verify(client,key)
    assert updated["status"]=="pending_review" and updated["history_count"]==1
    assert updated["validation"]["effect"]["net_cents"]==-291600
    assert award(client,key).status_code==422
    assert review(client,key,XUJIAHUI,"effective").status_code==200
    assert award(client,key).status_code==422
    with database.connect() as db:
        archived=db.execute("""SELECT prior_validation,prior_review_note,prior_reviewed_by FROM pilot_evidence_history
                              WHERE pilot_id=?""",(key,)).fetchone()
        assert tuple(archived)==tuple(original)
    assert verify(client,key)["history_count"]==1
    current=client.get("/api/regions/beijing/experiences/"+TRENCH).json()["reliability"]
    assert current["effective"]==1 and current["net_cents"]==-291600


def test_zero_control_net_sales_does_not_inflate_reward(connection05):
    client,database=connection05
    key=registered(client)
    with database.connect(write=True) as db:
        db.execute("""UPDATE enterprise_product_days SET returns=units,closing=opening+replenished
                  WHERE store_id='ec-hubin' AND product_id='SKU-TRENCH' AND day BETWEEN '2026-04-01' AND '2026-04-03'""")
    result=verify(client,key)["validation"]
    assert result["effect"] is None and result["evidence"]=="insufficient"
    assert any("对照同期净销量为零" in issue for issue in result["issues"])
    assert award(client,key).status_code==422


def test_ineffective_positive_observation_is_separate_from_contribution(connection05):
    client,_=connection05
    key=registered(client)
    verify(client,key)
    assert review(client,key,XUJIAHUI,"ineffective").status_code==200
    assert award(client,key).status_code==422
    totals=client.post(URL+"/overview",json={"scope":XIDAN}).json()["totals"]["synthetic"]
    assert totals["net_cents"]==0 and totals["ineffective_net_cents"]==200200 and totals["ineffective"]==1
    feedback=client.get("/api/regions/beijing/experiences/"+TRENCH).json()["reliability"]
    assert feedback["net_cents"]==0 and feedback["ineffective_net_cents"]==200200
    assert feedback["cases"][0]["net_cents"]==200200 and feedback["success_rate"]==0


def test_unrelated_activity_and_daily_extension_do_not_stale_seal_and_parallel_nomination_is_idempotent(connection05):
    client,database=connection05
    key=registered(client)
    assert verify(client,key)["validation"]["effect"]["net_cents"]==200200
    assert review(client,key,XUJIAHUI,"effective").status_code==200
    from scripts.refresh_demo import refresh
    assert refresh(database,clock=lambda:TODAY)["appended_days"]==1
    with database.connect(write=True) as db:
        db.execute("UPDATE verified_pilots SET note='仅更新补充备注' WHERE id=?",(key,))
    with ThreadPoolExecutor(4) as pool:
        answers=list(pool.map(lambda _:award(client,key),range(4)))
    assert [response.status_code for response in answers]==[200]*4
    payloads=[r.json() for r in answers]
    assert sorted(r["duplicate"] for r in payloads)==[False,True,True,True]
    assert {entry["nomination"]["amount_cents"] for entry in payloads}=={10010}
    with database.connect(write=True) as db:
        db.execute("UPDATE enterprise_marketing SET extra_cost_cents=500000 WHERE id='SYN-TRENCH-30-2-1-2'")
        assert db.execute("SELECT count(*) FROM pilot_nominations").fetchone()[0]==1
    original=award(client,key)
    assert original.status_code==200 and original.json()["duplicate"]
    assert original.json()["nomination"]["amount_cents"]==10010
    assert client.post(f"{URL}/{key}/verify",json=XUJIAHUI).status_code==409
