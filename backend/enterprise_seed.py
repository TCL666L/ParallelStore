
"""生成固定随机种子的企业经营样本。效果生成参数仅在本模块内使用。"""
import math
import random
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import NamedTuple

from .db import Database, database_path, dump

DAYS = 365
CHINA_TZ = timezone(timedelta(hours=8))
DAY = timedelta(days=1)
SEED = 483071
# 城市、位置、商圈、面积、客群、年龄占比、偏好、价格带（元）。
STORES = {
    "bj-xidan": ("北京", "西城区商业步行街", "核心商圈", 410, "游客、年轻家庭", (32, 41, 19, 8), "保暖、款式", 139, 599),
    "bj-wangjing": ("北京", "朝阳区写字楼片区", "办公商圈", 290, "白领、通勤客", (25, 51, 19, 5), "通勤、性价比", 99, 459),
    "ec-xujiahui": ("上海", "徐汇区商场", "核心商圈", 375, "通勤客、家庭", (28, 46, 20, 6), "通勤、面料功能", 129, 599),
    "ec-hubin": ("杭州", "上城区湖滨商业区", "旅游商圈", 320, "游客、学生", (41, 37, 17, 5), "换季搭配、轻便", 89, 399),
    "sc-tianhe": ("广州", "天河区交通枢纽商场", "核心商圈", 430, "年轻家庭、通勤客", (36, 43, 16, 5), "轻薄、防晒", 89, 499),
    "sc-nanshan": ("深圳", "南山区社区商业街", "社区商圈", 260, "社区居民、科技从业者", (21, 49, 23, 7), "速干、防泼水", 79, 359),
}
PRODUCTS = (
    ("SKU-DOWN", "城市长款羽绒服", "down", "羽绒服", 39900, 23300, ("冬", "秋"), "旧款", 0),
    ("SKU-TRENCH", "防泼水通勤风衣", "trench", "风衣", 29900, 16600, ("春", "秋"), "旧款", 0),
    ("SKU-SUN", "轻量防晒服", "sunscreen", "防晒服", 15900, 7600, ("夏", "春"), "新品", 0),
    ("SKU-KNIT", "圆领细针织衫", "knit", "针织衫", 17900, 9300, ("秋", "冬"), "旧款", 1),
    ("SKU-DENIM", "直筒牛仔裤", "denim", "牛仔裤", 19900, 9800, ("春", "夏", "秋", "冬"), "在售", 0),
    ("SKU-SHELL", "轻薄防泼水外套", "shell", "轻薄外套", 21900, 11100, ("春", "夏", "秋"), "新品", 0),
)
CLIMATE = {"北京": (13, 15, .19), "上海": (18, 11, .30), "杭州": (18, 11, .31),
           "广州": (23, 8, .36), "深圳": (24, 7, .36)}
AGE = ("18–24", "25–39", "40–54", "55+")

# 放假窗口与法定本日分开记录，调休周末归入工作日。
HOLIDAYS = {
    2025: [("元旦", "01-01", "01-01", ("01-01",)), ("春节", "01-28", "02-04", ("01-28","01-29","01-30","01-31")),
           ("清明", "04-04", "04-06", ("04-04",)), ("劳动节", "05-01", "05-05", ("05-01","05-02")),
           ("端午", "05-31", "06-02", ("05-31",)), ("国庆、中秋", "10-01", "10-08", ("10-01","10-02","10-03","10-06"))],
    2026: [("元旦", "01-01", "01-03", ("01-01",)), ("春节", "02-15", "02-23", ("02-16","02-17","02-18","02-19")),
           ("清明", "04-04", "04-06", ("04-05",)), ("劳动节", "05-01", "05-05", ("05-01","05-02")),
           ("端午", "06-19", "06-21", ("06-19",)), ("中秋", "09-25", "09-27", ("09-25",)),
           ("国庆", "10-01", "10-07", ("10-01","10-02","10-03"))],
    2027: [("元旦", "01-01", "01-03", ("01-01",)), ("春节", "02-05", "02-13", ("02-05","02-06","02-07","02-08")),
           ("清明", "04-03", "04-05", ("04-05",)), ("劳动节", "05-01", "05-05", ("05-01","05-02")),
           ("端午", "06-09", "06-09", ("06-09",)), ("中秋", "09-15", "09-15", ("09-15",)),
           ("国庆", "10-01", "10-07", ("10-01","10-02","10-03"))],
}
MAKEUP = {2025: {"01-26","02-08","04-27","09-28","10-11"},
          2026: {"01-04","02-14","02-28","05-09","09-20","10-10"},
          2027: {"01-31","02-14","05-08","09-26","10-09"}}


def calendar_row(day):
    month_day = day.strftime("%m-%d")
    holiday, statutory = next(((label, month_day in fixed) for label, first, last, fixed
                               in HOLIDAYS.get(day.year, ()) if first <= month_day <= last), (None, False))
    kind = "holiday" if holiday else "weekend" if day.weekday() >= 5 and month_day not in MAKEUP.get(day.year, ()) else "workday"
    return (day.isoformat(), day.isoweekday(), day.month, ("冬", "春", "夏", "秋")[(day.month % 12)//3],
            kind, holiday, int(statutory), int(day.year in HOLIDAYS))


class Campaign(NamedTuple):
    id: str
    store: str
    sku: str
    strategy: str
    version: int
    start: str
    end: str
    implemented: int
    concurrent: int
    cost: int
    cohort: str


def schedules(days):
    campaigns = []
    for source_index, (strategy, sku, season) in enumerate((
        ("SYN-DOWN-90", "SKU-DOWN", ("冬", "秋")),
        ("SYN-TRENCH-30", "SKU-TRENCH", ("春", "秋")),
    )):
        windows = [offset for offset, day in enumerate(days[:-3]) if
                   offset > 7 and offset % 13 == source_index * 4 and calendar_row(day)[3] in season]
        for wave, offset in enumerate(windows):
            for idx, store in enumerate(STORES):
                # 同区域同日保留执行及未执行样本，各轮交换分组。
                active = (idx + wave) % 2 == 0
                overlap = active and (wave * 3 + idx) % 9 == 0
                group = "{}-{}-{}".format(strategy, wave, idx//2)
                campaigns.append(Campaign("{}-{}".format(group, idx), store, sku, strategy, 1,
                                          days[offset].isoformat(), days[offset+2].isoformat(), int(active),
                                          int(overlap), (7000 + idx*600 + int(overlap)*2400) if active else 0, group))
    special = days[len(days)//2].isoformat()
    campaigns.append(Campaign("SYN-SHELL-LOCAL-1", "sc-nanshan", "SKU-SHELL", "SYN-SHELL-LOCAL",
                              1, special, special, 1, 1, 5000, None))
    return campaigns


def weather_row(day, city, rng):
    mean, swing, wet = CLIMATE[city]
    temp = round(mean + swing * math.cos((day.timetuple().tm_yday-205)*math.tau/365) + rng.gauss(0, 2.8), 1)
    rain = rng.random() < wet + (.13 if day.month in (5, 6, 7, 8) else 0)
    precip = round(rng.uniform(.4, 24), 1) if rain else 0
    weather = "雪" if rain and temp < 0 else "雨" if rain else rng.choices(("晴", "多云"), weights=(6, 4))[0]
    return (city, day.isoformat(), weather, temp, precip)


def daily_rows(days, campaigns, rng, opening_stock=None):
    offers = {}
    for campaign in campaigns:
        if campaign.implemented:
            current = date.fromisoformat(campaign.start)
            while current.isoformat() <= campaign.end:
                offers[campaign.store, current.isoformat(), campaign.sku] = campaign
                current += DAY
    stock = (dict(opening_stock) if opening_stock is not None else
             {(store, sku[0]): rng.randint(16, 70) for store in STORES for sku in PRODUCTS})
    calendar, weather, stores, products = [], [], [], []
    for day in days:
        context = calendar_row(day)
        calendar.append(context)
        key, _, month, season, kind, *_ = context
        weather_today = {city: weather_row(day, city, rng) for city in CLIMATE}
        weather.extend(weather_today.values())
        for i, (store, profile) in enumerate(STORES.items()):
            condition = weather_today[profile[0]]
            rain, temp = condition[4], condition[3]
            day_factor = 1 if kind == "workday" else (1.43 if kind == "holiday" else (1.08, 1.25, 1.33)[i%3])
            anomaly = "缩短营业时间" if rng.random() < .016 else None
            footfall = max(12, round((460, 320, 410, 345, 485, 315)[i]*day_factor
                                    * (0.74 if rain > 15 else .91 if rain else 1)
                                    * (.6 if anomaly else 1) * rng.uniform(.8, 1.21)))
            demand_rows = []
            for j, (sku, _, category, _, list_cents, cost, seasons, _, _) in enumerate(PRODUCTS):
                offer = offers.get((store, key, sku))
                price = (list_cents*90 + 50)//100 if offer and offer.strategy == "SYN-DOWN-90" else (
                    list_cents - 3000 if offer and offer.strategy == "SYN-TRENCH-30" else list_cents)
                response = (1.39, .95, 1.21, 1.02, .89, 1.13)[i] if offer else 1
                if offer and offer.concurrent:
                    response *= 1.14
                climate = max(.12, min(1.6, (21-temp)/22)) if category == "down" else (
                    min(1.6, max(.25, (temp-5)/18)) if category == "sunscreen" else
                    1.15 if category in ("shell", "trench") and rain else 1)
                signal = footfall*(.047+j*.002)*(1 if season in seasons else .48)*climate*response
                demand = max(0, round(rng.gauss(signal, max(1.4, signal*.21))))
                opening = stock[store, sku]
                received = rng.randint(35, 105) if opening < demand*1.35 + 3 and rng.random() > .18 else 0
                units = min(opening+received, demand)
                returned = sum(rng.random() < (.039 if offer else .025) for _ in range(units))
                closing = opening+received-units+returned
                stock[store, sku] = closing
                missing = int(demand > units or closing == 0)
                demand_rows.append(units)
                products.append((store, key, sku, opening, received, units, returned, closing, list_cents, price,
                                 cost, missing, "缺货" if missing else anomaly))
            buyers = min(footfall, sum(demand_rows), round(sum(demand_rows)/rng.uniform(1.10, 1.32)))
            stores.append((store, key, footfall, buyers, anomaly))
    return calendar, weather, stores, products


def initialize_enterprise(database, as_of=None):
    """首次初始化冻结数据窗口；传入相同截止日可重建同一数据集。"""
    yesterday = datetime.now(CHINA_TZ).date() - DAY
    as_of = as_of or yesterday
    if not isinstance(as_of, date) or as_of > yesterday:
        raise ValueError("仅可生成已经结束的自然日")
    with database.connect() as db:
        db.executescript(Path(__file__).with_name("enterprise.sql").read_text(encoding="utf-8"))
    with database.connect(write=True) as db:
        existing = db.execute("SELECT * FROM enterprise_dataset WHERE id=1").fetchone()
        if existing:
            return dict(existing)
        first = as_of - (DAYS-1)*DAY
        days = [first + offset*DAY for offset in range(DAYS)]
        campaigns = schedules(days)
        calendar, weather, stores, products = daily_rows(days, campaigns, random.Random(SEED))
        db.executemany("INSERT INTO enterprise_stores VALUES (?,?,?,?,?,?,?,?,?,?)",
                       ((key, city, location, district, size, audience, dump(dict(zip(AGE, ages))), prefs, low, high)
                        for key,(city,location,district,size,audience,ages,prefs,low,high) in STORES.items()))
        db.executemany("INSERT INTO enterprise_products VALUES (?,?,?,?,?,?,?,?,?)",
                       ((sku, name, code, label, price, cost, dump(seasons), state, sizes)
                        for sku,name,code,label,price,cost,seasons,state,sizes in PRODUCTS))
        db.executemany("INSERT INTO enterprise_calendar VALUES (?,?,?,?,?,?,?,?)", calendar)
        db.executemany("INSERT INTO enterprise_weather VALUES (?,?,?,?,?)", weather)
        db.executemany("INSERT INTO enterprise_store_days VALUES (?,?,?,?,?)", stores)
        db.executemany("""INSERT INTO enterprise_product_days
                       (store_id,day,product_id,opening,replenished,units,returns,closing,list_cents,price_cents,cost_cents,stockout,anomaly)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""", products)
        start = (first - 14*DAY).isoformat()
        db.executemany("INSERT INTO enterprise_strategy_versions VALUES (?,?,?,?,?,?,?,?,?)", [
            ("SYN-DOWN-90", 1, start, "旧款羽绒服九折", "unit_discount", "指定旧款九折", 90, None, "冷季，旧款库存积压"),
            ("SYN-TRENCH-30", 1, start, "换季风衣固定降价", "unit_markdown", "指定通勤风衣每件减三十元", None, 3000, "春秋换季，常用尺码齐全"),
            ("SYN-SHELL-LOCAL", 1, start, "薄外套陈列联动", "other", "入口展示与会员推广同期进行", None, None, "本地活动，暂无对照"),
        ])
        db.executemany("INSERT INTO enterprise_marketing VALUES (?,?,?,?,?,?,?,?,?,?,?)", campaigns)
        db.execute("INSERT INTO enterprise_dataset VALUES (1,?,?,'synthetic')", (first.isoformat(), as_of.isoformat()))
        return {"id": 1, "first_day": first.isoformat(), "last_day": as_of.isoformat(), "data_source": "synthetic"}


if __name__ == "__main__":
    import argparse
    from .seed import initialize_demo, initialize_simulation_demo

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--as-of", type=date.fromisoformat, help="历史截止日期，默认截至昨天")
    args = parser.parse_args()
    database = Database(database_path())
    initialize_demo(database)
    initialize_simulation_demo(database)
    from .smart_seed import initialize_history_demo, initialize_smart

    dataset = initialize_enterprise(database, args.as_of)
    initialize_smart(database)
    initialize_history_demo(database)
    print(dump(dataset))
