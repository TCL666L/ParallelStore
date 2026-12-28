"""独立、幂等的模拟数据初始化。运行 python -m backend.seed。"""
import json

from .db import Database, database_path, get_experience, insert_version, now
from .models import Experience

REGIONS = [
    ("beijing", "北京区", "寒冷干燥 · 冬季保暖"),
    ("east", "华东区", "湿润多变 · 通勤换季"),
    ("south", "华南区", "暖湿多雨 · 轻薄出行"),
]

STORES = [
    ("bj-xidan", "beijing", "西单门店", "m-linqiao", "林乔"),
    ("bj-wangjing", "beijing", "望京门店", "m-chengxu", "程栩"),
    ("ec-xujiahui", "east", "徐家汇门店", "m-shennan", "沈楠"),
    ("ec-hubin", "east", "湖滨门店", "m-yuyun", "俞芸"),
    ("sc-tianhe", "south", "天河门店", "m-hean", "何安"),
    ("sc-nanshan", "south", "南山门店", "m-xucheng", "许澄"),
]

OLD_BEIJING_TRIGGER = "连续七天日销低于五件且库存超过一百件"

SAMPLES = [
    ("PS-BJ-001", "bj-xidan", {
        "title": "寒潮后滞销羽绒服小幅调价", "category": "价格促销", "product": "长款羽绒服",
        "scenario": "寒潮过后客流回落，厚款仍有库存",
        "trigger": "七天基准销量不超过50件且期初库存至少100件，厚款仍有积压",
        "action": "给长款羽绒服打九折", "discount_pct": 90,
        "limitations": "新品和断码款不参加", "outcome": "店长观察到问价顾客更愿意试穿",
    }),
    ("PS-BJ-002", "bj-wangjing", {
        "title": "冬季叠穿搭配前移", "category": "商品陈列", "product": "针织衫、保暖背心",
        "scenario": "工作日晚间，周边办公人群集中进店",
        "trigger": "顾客常问室内外温差大怎么穿",
        "action": "在入口模特上展示可拆换的叠穿组合",
        "outcome": "店长反馈前台员工更容易讲清搭配",
    }),
    ("PS-EC-001", "ec-xujiahui", {
        "title": "换季积压风衣按款调整售价", "category": "价格促销", "product": "通勤风衣",
        "scenario": "梅雨季前后，退回门店的旧款风衣较多",
        "trigger": "同款多色库存积压且常用尺码仍齐全",
        "action": "对指定旧款每件减三十元", "markdown_amount": 30,
        "limitations": "新到货和断码款不参加", "outcome": "店长反馈指定旧款被问询得更频繁",
    }),
    ("PS-EC-002", "ec-hubin", {
        "title": "雨天橱窗突出防泼水通勤搭配", "category": "商品陈列", "product": "防泼水外套、速干裤",
        "scenario": "商场客流中雨天通勤者较多",
        "trigger": "遇上连日降雨且顾客频繁问面料打理方式",
        "action": "把防泼水外套和速干裤搭配摆到入口橱窗",
        "outcome": "店长反馈顾客更容易注意到面料卖点",
    }),
    ("PS-SC-001", "sc-tianhe", {
        "title": "潮湿天气的轻薄通勤搭配", "category": "关联销售", "product": "速干衬衫、透气内搭",
        "scenario": "回南天，顾客希望上班穿着轻便",
        "trigger": "顾客询问衣服被雨淋后是否容易干",
        "action": "试衣时提供可单穿的透气内搭一起比较",
        "limitations": "顾客只需要外套时不强推整套",
        "outcome": "店长反馈搭配建议更容易被顾客理解",
    }),
]


def demo_snapshot(fields):
    evidence = {}
    transcript = []
    for field, value in fields.items():
        if field in ("discount_pct", "markdown_amount"):
            evidence[field] = evidence["action"]
            continue
        transcript.append({"role": "demo", "text": value})
        evidence[field] = [{"turn": len(transcript), "quote": value}]
    execution_status = "active" if fields["category"] == "价格促销" else None
    return Experience(**fields, evidence=evidence, execution_status=execution_status), transcript


def correct_beijing_demo(database):
    """只为未修改的旧虚构卡片追加修正版，已保存快照始终保留原来源。"""
    identifier, store_id, fields = SAMPLES[0]
    with database.connect(write=True) as db:
        row = get_experience(db, "beijing", identifier)
        if not row["is_demo"] or row["provenance"] != "demo" or row["current_version"] != 1 or row["store_id"] != store_id:
            return 0
        original, evidence = demo_snapshot({**fields, "trigger": OLD_BEIJING_TRIGGER})
        current = Experience.model_validate_json(row["data"])
        compare = {"execution_status", "strategy_type"}
        if (current.model_dump(exclude=compare) != original.model_dump(exclude=compare)
                or json.loads(row["transcript"]) != evidence
                or current.execution_status not in (None, "active")
                or current.strategy_type not in (None, "unit_discount")):
            return 0
        corrected, transcript = demo_snapshot(fields)
        insert_version(db, identifier, 2, corrected, transcript, "demo", now())
        db.execute("UPDATE experiences SET current_version=2 WHERE id=?", (identifier,))
        return 1


def initialize_demo(database):
    database.initialize()
    with database.connect(write=True) as db:
        if db.execute("SELECT 1 FROM initialization WHERE name='stage01_demo'").fetchone():
            return 0
        stamp = now()
        for experience_id, store_id, fields in SAMPLES:
            store = db.execute("SELECT * FROM stores WHERE id=?", (store_id,)).fetchone()
            db.execute("INSERT INTO experiences VALUES (?,?,?,?,?,?,?)",
                       (experience_id, store["region_id"], store_id, store["manager_id"], 1, 1, stamp))
            experience, transcript = demo_snapshot(fields)
            insert_version(db, experience_id, 1, experience, transcript, "demo", stamp)
        db.execute("INSERT INTO initialization VALUES ('stage01_demo', ?)", (stamp,))
    return len(SAMPLES)


def initialize_simulation_demo(database):
    """独立补充第二条北京同品类策略，旧演示库也可幂等升级。"""
    identifier = "PS-BJ-003"
    with database.connect(write=True) as db:
        if db.execute("SELECT 1 FROM experiences WHERE id=?", (identifier,)).fetchone():
            return 0
        stamp = now()
        db.execute("INSERT INTO experiences VALUES (?,?,?,?,?,?,?)",
                   (identifier, "beijing", "bj-wangjing", "m-chengxu", 1, 1, stamp))
        action = "库存积压的旧款羽绒服统一打八五折"
        experience = Experience(
            title="旧款羽绒服换季折扣", category="价格促销", product="羽绒服",
            scenario="北京冬末换季，厚外套进入尾货清理", trigger="同款积压且基础尺码仍充足",
            action=action, limitations="新款与断码款不参加", discount_pct=85,
            execution_status="active", strategy_type="unit_discount",
            evidence={"action": [{"turn": 1, "quote": action}], "discount_pct": [{"turn": 1, "quote": action}]},
        )
        insert_version(db, identifier, 1, experience, [{"role": "demo", "text": action}], "demo", stamp)
        return 1


if __name__ == "__main__":
    database = Database(database_path())
    count = initialize_demo(database)
    count += initialize_simulation_demo(database)
    count += correct_beijing_demo(database)
    from datetime import date, datetime, timedelta
    from .enterprise_seed import CHINA_TZ, initialize_enterprise

    # 新演示库沿用有可复算试点的历史窗口；启动随后只追加缺失自然日。
    anchor = min(date(2026,12,26),datetime.now(CHINA_TZ).date()-timedelta(days=1))
    initialize_enterprise(database,anchor)
    from .smart_seed import initialize_history_demo, initialize_smart
    count += initialize_smart(database)
    count += initialize_history_demo(database)
    print("Demo records initialized: {}".format(count))
