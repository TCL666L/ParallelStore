
"""独立复算、无未来数据回测和实际接口验收。使用临时数据库。"""
import argparse
import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from decimal import Decimal, ROUND_CEILING, ROUND_HALF_UP
from fractions import Fraction
from pathlib import Path
from statistics import mean, median
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient

from backend.ai import DeepSeek
from backend.app import create_app
from backend.enterprise import product_catalog, store_info
from backend.models import Experience
from backend.smart_estimates import active_days, baseline, normal, observed_campaigns, paired_estimates, sku_panel
from backend.smart_seed import initialize_history_demo, initialize_smart
from backend.weather import LOCATIONS, Weather
from scripts.enterprise_check import new_database

AS_OF = date(2026,12,26)
DAY = AS_OF
SCOPES = {
    "bj-xidan":{"region":"beijing","store_id":"bj-xidan","manager_id":"m-linqiao","role":"regional"},
    "ec-xujiahui":{"region":"east","store_id":"ec-xujiahui","manager_id":"m-shennan","role":"regional"},
}


def record(output, name, value):
    output.mkdir(parents=True,exist_ok=True)
    (output/name).write_text(json.dumps(value,ensure_ascii=False,indent=2,allow_nan=False)+"\n",encoding="utf-8")


def launch(client, store, identity):
    scoped = {"scope":SCOPES[store],"target_store":store}
    response = client.post("/api/smart/run",json={**scoped,"mode":"replay","day":DAY.isoformat(),
                                              "strategy_id":identity,"version":1})
    response.raise_for_status()
    return scoped,response.json()


def audit_history(database):
    matched = []
    errors = []
    test_dates = [(DAY-timedelta(days=offset)).isoformat() for offset in range(1,61,3)]
    with database.connect() as db:
        profiles = {key:store_info(db,key) for key in LOCATIONS}
        active = active_days(db,DAY.isoformat())
        for product in product_catalog(db):
            sku = product["id"]
            panel = sku_panel(db,sku,DAY.isoformat())
            for store,history in panel.items():
                for day in test_dates:
                    current = history.get(day)
                    if not current or not normal(current,active):
                        continue
                    prior = {d:row for d,row in history.items() if d<day}
                    prediction = baseline(prior,active,day,current)
                    if prediction["units"] is None or prediction["naive"] is None:
                        continue
                    assert all(d<day for d in prediction["dates"])
                    errors.append({"store":store,"sku":sku,"day":day,"actual":current["net_units"],
                                   "match":prediction["units"],"naive":prediction["naive"]})
            if sku not in ("SKU-DOWN","SKU-TRENCH"):
                continue
            down=sku=="SKU-DOWN"
            policy=Experience(title=product["name"],category="价格促销",action="单件价格促销",
                              discount_pct=90 if down else None,markdown_amount=None if down else 30,
                              strategy_type="unit_discount" if down else "unit_markdown")
            # 审核全量候选，不引入单店实时约束。目标环境取当日之前最后一个合成观测。
            latest=panel["bj-xidan"][DAY.isoformat()]
            campaigns=observed_campaigns(db,sku,DAY.isoformat())
            found,_=paired_estimates(panel,active,campaigns,policy,"bj-xidan",latest,profiles,lambda _:True)
            def units(store,day):
                row=db.execute("SELECT units,returns FROM enterprise_product_days WHERE store_id=? AND day=? AND product_id=?",
                               (store,day,sku)).fetchone()
                return row[0]-row[1]
            for case in found:
                a,b=case["treatment_store"],case["control_store"]
                pre,during=case["pre_dates"],case["days"]
                def average(store,dates):
                    return Fraction(sum(units(store,d) for d in dates),len(dates))
                t0,t1,c0,c1=average(a,pre),average(a,during),average(b,pre),average(b,during)
                independent=(t1-t0)/t0-(c1-c0)/c0
                correct=abs(float(independent)-case["rate"])<1e-12
                assert correct and max(pre)<min(during) and max(during)<=DAY.isoformat()
                matched.append({"sku":sku,"activity":case["activity"],"control":case["control"],
                                "pre":pre,"during":during,"treated":a,"untreated":b,
                                "production":case["rate"],"independent":float(independent),"passed":correct})
    assert matched and errors
    actual=sum(row["actual"] for row in errors)
    return {"matched":len(matched),"negative":sum(row["production"]<0 for row in matched),"rows":matched,
            "backtest":{"n":len(errors),"date_range":[min(row["day"] for row in errors),max(row["day"] for row in errors)],
                        "method":"逐日时间切分；测试日天气作为当日可知条件；只评估正常未促销日；对照取此前7个正常日销量中位数",
                        **{key:{"mae":mean(abs(row[key]-row["actual"]) for row in errors),
                                "wape":sum(abs(row[key]-row["actual"]) for row in errors)/actual if actual else None}
                           for key in ("match","naive")}},
                        "time_split_before_target_sales":True}


def audit_demo_case(case):
    if not case["projection"]:
        return {"checked":False,"reason":"没有可独立复算的经营情景"}
    forecast = case["projection"]
    rows = case["cases"]
    stock = case["inventory"]["units"]
    def integer(value):
        return int(Decimal(str(value)).to_integral_value(rounding=ROUND_HALF_UP))

    base_units = min(stock,integer(median(case["baseline"]["actual_units"])))
    list_cents,cost = (case["product"][name] for name in ("list_cents","cost_cents"))
    sale_cents = list_cents-int(Decimal(str(case["strategy"]["markdown_amount"]))*100)
    cases = sorted((Fraction(str(x["rate"])),Fraction(str(x["similarity"]))) for x in rows)
    weight = sum(w for _,w in cases)
    check = []
    for position,percent in enumerate((Fraction(1,4),Fraction(1,2),Fraction(3,4))):
        cumulative = Fraction(0)
        for rate,w in cases:
            cumulative += w
            if cumulative>=weight*percent:
                break
        rate_decimal = Decimal(rate.numerator)/Decimal(rate.denominator)
        units = min(stock,max(0,integer(Decimal(base_units)*(1+rate_decimal))))
        result=forecast["scenarios"][position]
        margins = (sale_cents-cost)*units
        revenue = sale_cents*units
        assert result["metrics"]["price"]==sale_cents/100 and result["metrics"]["sales"]==units
        assert result["metrics"]["remaining"]==stock-units
        assert result["metrics"]["revenue"]==revenue/100 and result["metrics"]["gross_profit"]==margins/100
        assert result["changes"]["revenue"]==(revenue-list_cents*base_units)/100
        assert result["changes"]["gross_profit"]==(margins-(list_cents-cost)*base_units)/100
        assert result["historical_rate"]==float(rate)
        check.append({"label":result["label"],"sales":units,"gross_profit":margins/100,"revenue":revenue/100})
    needed = (Decimal((list_cents-cost)*base_units)/Decimal(sale_cents-cost)).to_integral_value(rounding=ROUND_CEILING)
    assert forecast["breakeven"]["units"]==needed
    assert forecast["baseline"]["sales"]==base_units
    return {"checked":True,"baseline_units":base_units,"breakeven_units":int(needed),"scenarios":check}


def verify_weather(output):
    weather = Weather()
    ids=("bj-xidan","ec-xujiahui","sc-tianhe")
    with ThreadPoolExecutor(3) as pool:
        results=list(pool.map(weather.get_weather,ids))
    report={"mode":"real_network","cities":dict(zip(("北京","上海","广州"),results)),
            "passed":all(r["status"]=="live" and r["temperature"] is not None for r in results)}
    record(output,"weather-stage04_1.json",report)
    return report["passed"]


def verify_online(client, output, provider, events):
    report={"mode":"real_online","configured":provider.configured,"model":provider.model,"requests":0,
            "raw":events,"pass":False}
    if not provider.configured:
        report["status"]="SKIPPED"
    else:
        scope, result = launch(client,"bj-xidan","PS-SMART-TRENCH")
        path="/api/smart/"+result["id"]
        report.update(requests=1,strategy=result["strategy"]["id"],version=result["strategy"]["version"],
                      case_count=result["estimate"]["count"],backend_facts=result["facts"])
        response=client.post(path+"/analyze",json=scope)
        delivered=response.json()
        report.update(http=response.status_code,validated=delivered,raw_passed=response.status_code==200)
        if response.status_code==200:
            saved=client.post(path+"/save",json=scope)
            read=client.post("/api/smart/history",json={**scope,"run_id":result["id"]})
            report["pass"]=(saved.status_code==read.status_code==200 and saved.json()==read.json()
                            and len(delivered.get("local_explanation",[]))==5
                            and read.json()["analysis"]==delivered and read.json()["projection"]==result["projection"])
            report.update(saved_http=saved.status_code,read_http=read.status_code)
        report["status"]="PASS" if report["pass"] else "FAIL"
    record(output,"deepseek-stage04_1.json",report)
    return report["pass"]


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output",type=Path,default=Path("review"))
    parser.add_argument("--weather",action="store_true")
    parser.add_argument("--deepseek-config",type=Path,help=".env 所在的项目目录，不复制凭证")
    args=parser.parse_args()
    if args.weather:
        return 0 if verify_weather(args.output) else 1
    events=[]
    def observe(content,finish):
        safe=re.sub(r"(?i)\b(?:sk-|bearer\s+)[\w-]{16,}","[REDACTED]",content) if content else content
        events.append({"content":safe,"finish_reason":finish})
    provider=DeepSeek(args.deepseek_config,response_observer=observe) if args.deepseek_config else None
    with TemporaryDirectory(prefix="ps-smart-check-") as temp:
        path=Path(temp)/"validation.sqlite3"
        database,_=new_database(path,AS_OF)
        initialize_smart(database)
        initialize_history_demo(database)
        with TestClient(create_app(path,provider=provider)) as client:
            if provider is not None:
                return 0 if verify_online(client,args.output,provider,events) else 1
            report=audit_history(database)
            report["demo"]={}
            report["independent_demo"]={}
            for name,store,identity in (("A","bj-xidan","PS-SMART-TRENCH"),("B","ec-xujiahui","PS-SMART-TRENCH"),
                                        ("C","bj-xidan","PS-SMART-SUN")):
                _,case=launch(client,store,identity)
                report["demo"][name]={k:case[k] for k in ("mode","day","cutoff","store","strategy","estimate","fit","projection","decision")}
                report["independent_demo"][name]=audit_demo_case(case)
            record(args.output,"estimates-stage04_1.json",report)
            print("matched",report["matched"],"negative",report["negative"],"backtest",report["backtest"])
    return 0


if __name__=="__main__":
    raise SystemExit(main())
