
"""可独立初始化的虚构智能推演经验。历史价格、库存和活动记录保持原样。"""
from .db import insert_version
from .models import Experience

MARKER = "smart_demo_v1"


def initialize_smart(database):
    with database.connect(write=True) as db:
        anchor = db.execute("SELECT first_day FROM enterprise_dataset WHERE id=1").fetchone()
        if not anchor or db.execute("SELECT 1 FROM initialization WHERE name=?", (MARKER,)).fetchone():
            return 0
        stamp = anchor[0]+"T00:00:00Z"
        items = [
            ("PS-SMART-TRENCH","通勤风衣直降三十元","通勤风衣","对指定通勤风衣每件减三十元",
             "SKU-TRENCH","trench","unit_markdown",None,30),
            ("PS-SMART-SUN","防晒服单件九折","防晒服","单件防晒服打九折",
             "SKU-SUN","sunscreen","unit_discount",90,None),
        ]
        for identity,title,product,action,sku,category,kind,pct,markdown in items:
            experience = Experience(title=title,category="价格促销",product=product,action=action,
                                    strategy_type=kind,discount_pct=pct,markdown_amount=markdown,execution_status="active",
                                    business_context={"product_id":sku,"category_id":category,"goal":"inventory",
                                                      "combined_marketing":False})
            db.execute("INSERT INTO experiences VALUES (?,?,?,?,1,1,?)",
                       (identity,"beijing","bj-xidan","m-linqiao",stamp))
            insert_version(db,identity,1,experience,[{"role":"demo","text":action}],"demo",stamp)
        db.execute("INSERT INTO experience_sharing VALUES (?,?,?)", ("PS-SMART-TRENCH",1,stamp))
        db.execute("INSERT INTO initialization VALUES (?,?)",(MARKER,stamp))
        return len(items)


HISTORY_MARKER = "smart_historical_demo_v1"


def initialize_history_demo(database):
    """早期合成经验只为演示历史开放。原经验、活动、销量与库存不改。"""
    with database.connect(write=True) as db:
        anchor = db.execute("SELECT first_day FROM enterprise_dataset WHERE id=1 AND data_source='synthetic'").fetchone()
        if not anchor or db.execute("SELECT 1 FROM initialization WHERE name=?",(HISTORY_MARKER,)).fetchone():
            return 0
        stamp = anchor[0]+"T00:00:00Z"
        items = (
            ("PS-HIST-BJ-DISPLAY","beijing","bj-wangjing","m-chengxu",
             Experience(title="虚构样例：通勤区陈列",category="商品陈列",product="针织衫",action="将常用尺码陈列在通勤区")),
            ("PS-HIST-EC-SHELL","east","ec-xujiahui","m-shennan",
             Experience(title="虚构样例：外套单件折扣",category="价格促销",product="轻薄外套",action="轻薄外套单件打九五折",
                        discount_pct=95,execution_status="active",strategy_type="unit_discount",
                        business_context={"product_id":"SKU-SHELL","category_id":"shell"})),
            ("PS-HIST-EC-DISPLAY","east","ec-hubin","m-yuyun",
             Experience(title="虚构样例：针织衫尺码展示",category="商品陈列",product="针织衫",action="并排展示针织衫的常用尺码")),
        )
        for identity,region,store,manager,card in items:
            db.execute("INSERT INTO experiences VALUES (?,?,?,?,1,1,?)",(identity,region,store,manager,stamp))
            insert_version(db,identity,1,card,[{"role":"demo","text":card.action}],"demo",stamp)
        db.execute("INSERT INTO initialization VALUES (?,?)",(HISTORY_MARKER,stamp))
        return len(items)
