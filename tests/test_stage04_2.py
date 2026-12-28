
"""两份快照及 AI 建议由 Stage 04 原版程序在独立库中生成。"""
import json
from pathlib import Path

import pytest

from backend.smart import advice, read_snapshot, summarize_row
from scripts.stage042_check import Recorder

FIXTURE = Path(__file__).with_name("fixtures")/"stage04-smart-views.json"


@pytest.fixture(scope="module")
def saved_views():
    with FIXTURE.open(encoding="utf-8") as f:
        return json.load(f)


@pytest.mark.parametrize("name,decision,has_analysis", [
    ("beijing_saved","trial",True),("shanghai_saved","hold",False),
])
def test_read_genuine_stage04_snapshot_uses_inventory_in_all_views(saved_views,name,decision,has_analysis):
    row=saved_views[name]
    old=json.loads(row["snapshot"])
    assert old["rule_version"]=="PS-MATCH-1" and old["decision"]=="trial" and row["analysis"]
    assert "goal" not in old and "source_store" not in old and all("code" not in c for c in old["conditions"])
    visible=summarize_row(row)
    assert visible["goal"]=="inventory" and visible["source_store"]=={}
    assert visible["projection"]==old["projection"]
    assert all(c["code"]=="unknown" for c in visible["conditions"])
    assert [c["state"] for c in visible["conditions"]]==[c["state"] for c in old["conditions"]]
    assert visible["recorded_decision"]=="trial" and visible["decision"]==decision
    assert visible["facts"][1]=="经营目标为消化库存。"
    assert any(r["code"]=="inventory_target" for r in visible["decision_reasons"])
    assert (visible["analysis"] is not None)==has_analysis
    provider=Recorder()
    updated=advice(visible,provider)
    prompt=provider.payloads[0]
    assert prompt["context"]["goal"]=="inventory" and updated["recommendation"]==decision
    assert "消化库存" in prompt["local_facts"]["decision"]
    assert "消化库存" in next(x["text"] for x in updated["local_explanation"] if x["topic"]=="decision")


@pytest.mark.parametrize("top,nested,expected", [
    ("profit","inventory","profit"),("revenue","traffic","revenue"),
    (None,"traffic","traffic"),("unsupported","inventory","inventory"),
    (None,"revenue","revenue"),([], "profit","profit"),({},None,"profit"),
    (None,None,"profit"),("","unknown","profit"),
])
def test_canonical_goal_takes_valid_top_then_strategy_and_default(saved_views,top,nested,expected):
    old=json.loads(saved_views["beijing_saved"]["snapshot"])
    old["goal"]=top
    old["strategy"]["context"]["goal"]=nested
    original_state=old["conditions"][0]["state"]
    normalized=read_snapshot({"snapshot":json.dumps(old)})
    assert normalized["goal"]==expected
    assert normalized["conditions"][0]["state"]==original_state
    assert normalized["conditions"][0]["code"]=="unknown"
    assert normalized["source_store"]=={}
