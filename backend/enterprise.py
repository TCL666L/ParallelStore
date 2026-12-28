
"""查询合成经营数据和门店画像，统一应用历史截止日。"""
import json
from datetime import date, timedelta
from typing import Optional

from fastapi import APIRouter, Query

from .db import ProjectError

SOURCE = "synthetic"
PROFILE_PERIODS = (7, 30, 90, 365)
DATASET_SQL = "SELECT first_day,last_day FROM enterprise_dataset WHERE id=1"


def date_window(db, start=None, end=None, as_of=None):
    if start and end and start > end:
        raise ProjectError(422, "开始日期不能晚于结束日期。")
    anchor = db.execute(DATASET_SQL).fetchone()
    if not anchor:
        return None, None
    first, last = map(date.fromisoformat, anchor)
    return max(first, start or first).isoformat(), min(last, end or last, as_of or last).isoformat()


def store_info(db, store_id, region=None):
    row = db.execute("""SELECT p.*,s.name AS name,s.region_id
                     FROM enterprise_stores p JOIN stores s ON s.id=p.store_id
                     WHERE p.store_id=?""", (store_id,)).fetchone()
    if not row or (region is not None and row["region_id"] != region):
        raise ProjectError(404, "当前区域中找不到该门店的经营档案。")
    data = dict(row)
    data["age_distribution"] = json.loads(data["age_distribution"])
    return data


def product_catalog(db):
    return [{**dict(row), "seasons": json.loads(row["seasons"])} for row in db.execute(
        "SELECT * FROM enterprise_products ORDER BY category")]


def result_rows(cursor):
    return [dict(row) for row in cursor]


def rows_for(db, query, store_id, start, end, as_of, extra=()):
    first, last = date_window(db, start, end, as_of)
    return result_rows(db.execute(query, (store_id, first, last, *extra)))


def get_store_history(db, store_id, start=None, end=None, as_of=None):
    store_info(db, store_id)
    return rows_for(db, """
        WITH totals AS (
            SELECT day,SUM(revenue_cents) AS revenue_cents,SUM(profit_cents) AS profit_cents,
                   SUM(units-returns) AS net_units FROM enterprise_product_days
            WHERE store_id=?1 AND day BETWEEN ?2 AND ?3 GROUP BY day
        )
        SELECT d.day,d.store_id,d.footfall,d.buyers,d.anomaly,c.weekday,c.month,c.day_type,c.season,c.holiday,
               c.statutory,c.calendar_verified,w.weather,w.temperature,w.rain_mm,
               t.revenue_cents,t.profit_cents,t.net_units,
               1.0*d.buyers/NULLIF(d.footfall,0) AS conversion,'synthetic' AS data_source
        FROM enterprise_store_days d
        JOIN enterprise_calendar c USING(day)
        JOIN enterprise_stores s USING(store_id)
        JOIN enterprise_weather w ON w.city=s.city AND w.day=d.day
        JOIN totals t USING(day)
        WHERE d.store_id=?1 AND d.day BETWEEN ?2 AND ?3 ORDER BY d.day
    """, store_id, start, end, as_of)


def get_product_history(db, store_id, product_id=None, start=None, end=None, as_of=None):
    store_info(db, store_id)
    if product_id and not db.execute("SELECT 1 FROM enterprise_products WHERE id=?", (product_id,)).fetchone():
        raise ProjectError(404, "找不到指定商品。")
    return rows_for(db, """
        SELECT d.*,p.name,p.category,p.category_name,'synthetic' AS data_source
        FROM enterprise_product_days d JOIN enterprise_products p ON p.id=d.product_id
        WHERE d.store_id=? AND d.day BETWEEN ? AND ? AND (?4 IS NULL OR d.product_id=?4)
        ORDER BY d.day,d.product_id
    """, store_id, start, end, as_of, (product_id,))


def get_inventory(db, store_id, day, product_id=None, as_of=None):
    keys = ("store_id", "day", "product_id", "name", "category", "opening", "replenished", "closing", "stockout", "data_source")
    return [{key: row[key] for key in keys}
            for row in get_product_history(db, store_id, product_id, day, day, as_of)]


def get_environment_history(db, store_id, start=None, end=None, as_of=None):
    store_info(db, store_id)
    return rows_for(db, """
        SELECT w.*,c.weekday,c.month,c.season,c.day_type,c.holiday,c.statutory,c.calendar_verified,
               'synthetic' AS data_source
        FROM enterprise_stores s JOIN enterprise_weather w USING(city) JOIN enterprise_calendar c USING(day)
        WHERE s.store_id=? AND w.day BETWEEN ? AND ? ORDER BY w.day
    """, store_id, start, end, as_of)


def get_marketing_history(db, store_id, product_id=None, start=None, end=None, as_of=None):
    store_info(db, store_id)
    return rows_for(db, """
        SELECT m.id,m.store_id,m.product_id,m.strategy_id,m.version,m.starts_on,MIN(m.ends_on,?3) AS ends_on,
               m.implemented,m.concurrent,
               CASE WHEN m.ends_on<=?3 THEN m.extra_cost_cents END AS extra_cost_cents,
               m.cohort,s.title,s.strategy_type,s.action,s.discount_pct,s.markdown_cents,s.conditions,
               EXISTS(SELECT 1 FROM enterprise_marketing a WHERE a.cohort=m.cohort AND a.implemented<>m.implemented
                     AND a.product_id=m.product_id AND a.starts_on<=MIN(m.ends_on,?3) AND a.ends_on>=MAX(m.starts_on,?2))
               AS has_control,
               COUNT(p.day) AS observed_days, SUM(p.units-p.returns) AS net_units,
               SUM(p.revenue_cents) AS revenue_cents,SUM(p.profit_cents) AS profit_cents,'synthetic' AS data_source
        FROM enterprise_marketing m
        JOIN enterprise_strategy_versions s ON s.id=m.strategy_id AND s.version=m.version
        LEFT JOIN enterprise_product_days p ON p.store_id=m.store_id AND p.product_id=m.product_id
                    AND p.day BETWEEN MAX(m.starts_on,?2) AND MIN(m.ends_on,?3)
        WHERE m.store_id=?1 AND ?2<=?3 AND m.starts_on<=?3 AND m.ends_on>=?2
              AND s.available_from<=m.starts_on AND (?4 IS NULL OR m.product_id=?4)
        GROUP BY m.id ORDER BY m.starts_on,m.id
    """, store_id, start, end, as_of, (product_id,))


def get_strategy(db, strategy_id, version=None, as_of=None, region=None):
    """按版本及可知日期读取策略，历史合成档案与当前经验明确区分。"""
    limit = (as_of or date.max).isoformat()
    seed = db.execute("""SELECT *, 'synthetic' AS data_source FROM enterprise_strategy_versions
                       WHERE id=? AND (?2 IS NULL OR version=?2) AND available_from<=?
                       ORDER BY version DESC LIMIT 1""", (strategy_id, version, limit)).fetchone()
    if seed:
        return dict(seed)
    row = db.execute("""
        SELECT e.id,e.region_id,e.store_id,v.version,v.updated_at,v.data,s.manager_name
        FROM experiences e JOIN experience_versions v ON v.experience_id=e.id JOIN stores s ON s.id=e.store_id
        WHERE e.id=? AND (?2 IS NULL OR v.version=?2) AND date(v.updated_at,'+8 hours')<=?
              AND (?4 IS NULL OR e.region_id=?4)
        ORDER BY v.version DESC LIMIT 1""", (strategy_id, version, limit, region)).fetchone()
    if not row:
        raise ProjectError(404, "该策略在截止日期内不可用。")
    data = json.loads(row["data"])
    context = data.get("business_context")
    if context:
        context = {key: value for key, value in context.items() if key != "evidence"}
    source = dict(row)
    del source["data"]
    return {**source, **{key: data.get(key) for key in ("title", "product", "category", "strategy_type", "action",
                                                           "trigger", "limitations", "discount_pct", "markdown_amount")},
            "business_context": context, "data_source": "experience"}


def grouped(rows, field):
    groups = {}
    for row in rows:
        groups.setdefault(row[field], []).append(row)
    return [{"label": label, **summary(values)} for label, values in sorted(groups.items())]


def summary(rows):
    count = len(rows)
    footfall = sum(row["footfall"] for row in rows)
    buyers = sum(row["buyers"] for row in rows)
    revenue = sum(row["revenue_cents"] for row in rows)
    profit = sum(row["profit_cents"] for row in rows)
    return {"days": count, "footfall": footfall, "buyers": buyers, "revenue_cents": revenue, "profit_cents": profit,
            "daily_footfall": footfall/count if count else None, "daily_revenue_cents": revenue/count if count else None,
            "daily_profit_cents": profit/count if count else None, "conversion": buyers/footfall if footfall else None,
            "basket_cents": revenue/buyers if buyers else None, "margin": profit/revenue if revenue else None}


def get_store_profile(db, store_id, days=30, as_of=None):
    if days not in PROFILE_PERIODS:
        raise ProjectError(422, "画像时间范围请选择 7、30、90 或 365 天。")
    store = store_info(db, store_id)
    _, anchor = date_window(db, as_of=as_of)
    if not anchor:
        raise ProjectError(404, "门店历史数据尚未初始化。")
    end = date.fromisoformat(anchor)
    start = end-timedelta(days=days-1)
    rows = get_store_history(db, store_id, start, end, as_of)
    sales = rows_for(db, """
        SELECT p.category,p.category_name,p.id AS product_id,SUM(d.units-d.returns) AS net_units,
               SUM(d.revenue_cents) AS revenue_cents,SUM(d.profit_cents) AS profit_cents,
               SUM(d.stockout) AS stockout_days,COUNT(*) AS days,
               MAX(CASE WHEN d.day=(SELECT MAX(b.day) FROM enterprise_store_days b
                        WHERE b.store_id=?1 AND b.day BETWEEN ?2 AND ?3) THEN d.closing END) AS closing
        FROM enterprise_product_days d JOIN enterprise_products p ON p.id=d.product_id
        WHERE d.store_id=?1 AND d.day BETWEEN ?2 AND ?3 GROUP BY p.id ORDER BY revenue_cents DESC,p.id
    """, store_id, start, end, as_of)
    marketing = get_marketing_history(db, store_id, start=start, end=end, as_of=as_of)
    return {"store": store, "data_source": SOURCE, "period_days": days,
            "start": rows[0]["day"] if rows else None, "end": rows[-1]["day"] if rows else None, "as_of": anchor,
            "metrics": summary(rows), "trend": rows, "products": sales, "by_day_type": grouped(rows, "day_type"),
            "by_weather": grouped(rows, "weather"), "marketing": marketing}


def router(database):
    routes = APIRouter(prefix="/api/regions/{region}")

    @routes.get("/stores/{store_id}/profile")
    def store_profile(region: str, store_id: str, days: int = 30, as_of: Optional[date] = None):
        with database.connect() as db:
            store_info(db, store_id, region)
            return get_store_profile(db, store_id, days, as_of)

    @routes.get("/stores/{store_id}/history/{kind}")
    def history(region: str, store_id: str, kind: str, start: Optional[date] = None, end: Optional[date] = None,
                as_of: Optional[date] = None, day: Optional[date] = None, product_id: Optional[str] = None):
        with database.connect() as db:
            store_info(db, store_id, region)
            if kind == "inventory" and day is not None:
                return get_inventory(db, store_id, day, product_id, as_of)
            if kind == "product":
                return get_product_history(db, store_id, product_id, start, end, as_of)
            if kind == "marketing":
                return get_marketing_history(db, store_id, product_id, start, end, as_of)
            if kind in ("store", "environment"):
                query = get_store_history if kind == "store" else get_environment_history
                return query(db, store_id, start, end, as_of)
            raise ProjectError(422, "请选择有效的历史类型；库存查询还需要日期。")

    @routes.get("/strategy-history/{strategy_id}")
    def strategy(region: str, strategy_id: str, version: Optional[int] = Query(None, ge=1), as_of: Optional[date] = None):
        with database.connect() as db:
            return get_strategy(db, strategy_id, version, as_of, region)

    return routes
