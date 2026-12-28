
"""仅为已初始化的合成样本追加已结束自然日。"""
import argparse
import json
import random
from datetime import date, datetime, timezone

from backend.db import Database, database_path, dump
from backend.enterprise_seed import CHINA_TZ, DAY, PRODUCTS, SEED, STORES, daily_rows
from backend.smart_seed import MARKER
from scripts.backup_database import backup_snapshot, check


def expected_products():
    return {p[0]:(p[4], p[5], list(p[6]),p[7],p[8]) for p in PRODUCTS}


def refresh(database, through=None, clock=None):
    clock = clock or (lambda: datetime.now(timezone.utc))
    yesterday = clock().astimezone(CHINA_TZ).date()-DAY
    through = through or yesterday
    if through>yesterday:
        raise ValueError("演示经营数据只能补充到已结束的自然日。")
    if not database.path.is_file():
        return {"appended_days":0,"status":"not_managed"}
    # 获取写入锁再核对并备份，其他更新者无法在备份与提交之间改变数据库。
    with database.connect(write=True) as db:
        table = db.execute("SELECT 1 FROM sqlite_master WHERE name='enterprise_dataset' AND type='table'").fetchone()
        if not table:
            return {"appended_days":0,"status":"not_managed"}
        dataset = db.execute("SELECT * FROM enterprise_dataset WHERE id=1").fetchone()
        if not dataset or dataset["data_source"]!="synthetic":
            return {"appended_days":0,"status":"not_managed"}
        initialized = db.execute("SELECT 1 FROM sqlite_master WHERE name='initialization' AND type='table'").fetchone()
        if not initialized or not db.execute("SELECT 1 FROM initialization WHERE name=?",(MARKER,)).fetchone():
            return {"appended_days":0,"status":"not_managed"}
        anchor = date.fromisoformat(dataset["last_day"])
        if through<=anchor:
            return {"appended_days":0,"status":"up_to_date","last_day":anchor.isoformat()}
        # 确认是项目内置合成目录。保留不认识的目录、真实数据和导入数据。
        catalog = {row["id"]:(row["list_cents"],row["cost_cents"],json.loads(row["seasons"]),
                              row["lifecycle"],row["broken_sizes"])
                   for row in db.execute("SELECT * FROM enterprise_products")}
        stores = {row["store_id"]:row["city"] for row in db.execute("SELECT store_id,city FROM enterprise_stores")}
        if catalog!=expected_products() or stores!={key:data[0] for key,data in STORES.items()}:
            return {"appended_days":0,"status":"not_managed"}
        bound = anchor.isoformat()
        for table in ("enterprise_calendar","enterprise_weather","enterprise_store_days","enterprise_product_days"):
            if db.execute(f"SELECT 1 FROM {table} WHERE day>? LIMIT 1",(bound,)).fetchone():
                raise RuntimeError("合成窗口末日后已有记录，保留原状并停止续期。")
        if db.execute("SELECT 1 FROM enterprise_marketing WHERE ends_on>? LIMIT 1",(bound,)).fetchone():
            raise RuntimeError("存在超出合成窗口的既有营销活动，保留原状并停止续期。")
        stock = {(r["store_id"],r["product_id"]):r["closing"] for r in db.execute(
            "SELECT store_id,product_id,closing FROM enterprise_product_days WHERE day=?",(bound,))}
        if set(stock)!={(store,sku[0]) for store in STORES for sku in PRODUCTS}:
            raise RuntimeError("演示窗口末日的库存不完整，保留原状并停止续期。")
        with database.connect() as source:
            backup = backup_snapshot(source,database.path.resolve(),"demo-refresh")
        day = anchor+DAY
        while day<=through:
            # 每日独立种子，逐日与一次性追补结果相同。续期不生成营销活动。
            calendar,weather,stores_rows,products = daily_rows([day],[],random.Random(SEED^day.toordinal()),stock)
            db.executemany("INSERT INTO enterprise_calendar VALUES (?,?,?,?,?,?,?,?)",calendar)
            db.executemany("INSERT INTO enterprise_weather VALUES (?,?,?,?,?)",weather)
            db.executemany("INSERT INTO enterprise_store_days VALUES (?,?,?,?,?)",stores_rows)
            db.executemany("""INSERT INTO enterprise_product_days
                (store_id,day,product_id,opening,replenished,units,returns,closing,list_cents,price_cents,cost_cents,stockout,anomaly)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",products)
            stock = {(row[0],row[2]):row[7] for row in products}
            day += DAY
        db.execute("UPDATE enterprise_dataset SET last_day=? WHERE id=1",(through.isoformat(),))
        check(db)
        return {"appended_days":(through-anchor).days,"status":"updated","last_day":through.isoformat(),"backup":backup.name}


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--through",type=date.fromisoformat)
    args=parser.parse_args()
    print(dump(refresh(Database(database_path()),args.through)))
