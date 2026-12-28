
"""可追溯的基线和同 cohort 历史对照。只读取观察值。"""
from datetime import date,timedelta
from statistics import mean,median

from .history_evidence import expected_activity, expected_price

PRE_DAYS = 42
BASE_DAYS = 84
MIN_PRE_DAYS = 4
MIN_BASE_UNITS = 4
MIN_SIMILARITY = .42
MAX_PRE_TREND_GAP = .85


def sku_panel(db, sku, until):
    sql = """SELECT p.*, d.anomaly AS store_anomaly, c.day_type, c.weekday,c.season,c.calendar_verified,
                    w.weather,w.temperature,s.city, p.units-p.returns AS net_units
             FROM enterprise_product_days p JOIN enterprise_store_days d USING(store_id,day)
             JOIN enterprise_calendar c USING(day) JOIN enterprise_stores s USING(store_id)
             JOIN enterprise_weather w ON w.day=p.day AND w.city=s.city
             WHERE p.product_id=? AND p.day<=? ORDER BY p.day,p.store_id"""
    rows = {}
    for row in db.execute(sql,(sku,until)):
        rows.setdefault(row["store_id"],{})[row["day"]]=dict(row)
    return rows


def observed_campaigns(db, sku, until):
    return [dict(row) for row in db.execute("""
        SELECT m.*,s.strategy_type,s.discount_pct,s.markdown_cents FROM enterprise_marketing m
        JOIN enterprise_strategy_versions s ON s.id=m.strategy_id AND s.version=m.version
        WHERE m.product_id=? AND m.ends_on<=? AND s.available_from<=m.starts_on
        ORDER BY m.starts_on,m.id
    """,(sku,until))]


def active_days(db, until):
    # 不使用结束日之后才可知的观察值，同时把跨越截止日的已开始活动纳入污染屏蔽。
    active = {}
    for row in db.execute("""SELECT id, store_id,starts_on,MIN(ends_on,?) AS ends_on
                             FROM enterprise_marketing WHERE implemented=1 AND starts_on<=?""",(until,until)):
        day = date.fromisoformat(row["starts_on"])
        while day.isoformat() <= row["ends_on"]:
            active.setdefault((row["store_id"],day.isoformat()),set()).add(row["id"])
            day += timedelta(days=1)
    return active


def usable(row):
    return not (row["stockout"] or row["anomaly"] or row["store_anomaly"])


def normal(row, active):
    return usable(row) and row["price_cents"]==row["list_cents"] and not active.get((row["store_id"],row["day"]))


def similar_day(row, context):
    values = []
    for key in ("day_type","season","weather"):
        if context.get(key) is not None:
            values.append(float(row[key]==context[key]))
    if context.get("temperature") is not None:
        values.append(max(0.,1-abs(row["temperature"]-context["temperature"])/18))
    return mean(values) if values else .5


def baseline(history, active, on_day, environment):
    earliest = (date.fromisoformat(on_day)-timedelta(days=BASE_DAYS)).isoformat()
    candidates = [row for day,row in history.items() if earliest<=day<on_day and normal(row,active)]
    ranked = sorted(candidates,key=lambda row:(similar_day(row,environment),row["day"]),reverse=True)
    sample = ranked[:12]
    naive = sorted(candidates,key=lambda row:row['day'])[-7:]
    return {"units":median([row["net_units"] for row in sample]) if len(sample)>=5 else None,
            "dates":[row["day"] for row in sample],"actual_units":[row["net_units"] for row in sample],
            "eligible_days":len(candidates),"method":"近84日正常记录，日期类型、季节、天气、气温相似度排序，同分取近12日销量中位数",
            "naive":median([row["net_units"] for row in naive]) if len(naive)>=5 else None}


def relative_change(t0,t1,c0,c1):
    if t0 < MIN_BASE_UNITS or c0 < MIN_BASE_UNITS:
        return None
    return t1/t0-c1/c0


def weighted_quantile(values, q):
    if not values or not 0<=q<=1 or any(w<=0 for _,w in values):
        raise ValueError("Invalid weighted sample")
    target = q*sum(w for _,w in values)
    running = 0
    for value,weight in sorted(values):
        running += weight
        if running >= target:
            return value
    return max(value for value,_ in values)


def paired_estimates(panel, active, campaigns, experience, target_store, environment, profiles, constraints):
    cohorts = {}
    for row in campaigns:
        if row["cohort"]:
            cohorts.setdefault(row["cohort"],[]).append(row)
    seen, accepted, excluded = set(), [], []
    for tr in campaigns:
        if not tr["implemented"] or not expected_activity(experience,tr):
            continue
        details = {"activity":tr["id"],"cohort":tr["cohort"],"treatment_store":tr["store_id"],
                   "sku":tr["product_id"],"start":tr["starts_on"],"end":tr["ends_on"]}
        ct = next((item for item in cohorts.get(tr["cohort"],[]) if not item["implemented"]
                   and item["store_id"]!=tr["store_id"] and expected_activity(experience,item)
                   and (item["starts_on"],item["ends_on"])==(tr["starts_on"],tr["ends_on"])),None)
        if ct:
            details.update(control=ct["id"],control_store=ct["store_id"])
        def reject(reason):
            excluded.append({**details,"reason":reason})
        if not ct or not tr["cohort"] or tr["cohort"] in seen:
            reject("缺少同期独立对照或同组已入选")
            continue
        if tr["concurrent"] or ct["concurrent"]:
            reject("组合营销")
            continue
        a,b = panel.get(tr["store_id"],{}),panel.get(ct["store_id"],{})
        start, finish = map(date.fromisoformat,(tr["starts_on"],tr["ends_on"]))
        days = [(start+timedelta(days=i)).isoformat() for i in range((finish-start).days+1)]
        if any(day not in a or day not in b for day in days):
            reject("活动覆盖不足")
            continue
        rows_a,rows_b = [a[d] for d in days],[b[d] for d in days]
        if not all(usable(row) for row in rows_a+rows_b):
            reject("活动期缺货或异常营业")
            continue
        if any(active.get((tr["store_id"],day),set())!={tr["id"]} or active.get((ct["store_id"],day)) for day in days):
            reject("同期存在其他活动或处理标记不一致")
            continue
        if any(row["price_cents"]!=expected_price(experience,row["list_cents"]) or row["units"]<=0 for row in rows_a):
            reject("处理价格异常或没有可验证实际成交")
            continue
        if any(row["price_cents"]!=row["list_cents"] or row["units"]<=0 for row in rows_b):
            reject("对照价格异常或没有可验证实际成交")
            continue
        if any(not constraints(row) for row in rows_a):
            reject("样本活动不满足必要条件或无法核实")
            continue
        if (any(row_a["day_type"]!=row_b["day_type"] or row_a["season"]!=row_b["season"] for row_a,row_b in zip(rows_a,rows_b))
                or mean(abs(row_a["temperature"]-row_b["temperature"]) for row_a,row_b in zip(rows_a,rows_b))>9):
            reject("同期日历或气温不可比")
            continue
        earliest = (start-timedelta(days=PRE_DAYS)).isoformat()
        kinds, seasons = {row["day_type"] for row in rows_a},{row["season"] for row in rows_a}
        pre = [d for d in a if earliest<=d<tr["starts_on"] and d in b and a[d]["day_type"] in kinds
               and a[d]["season"] in seasons and normal(a[d],active) and normal(b[d],active)][-12:]
        if len(pre)<MIN_PRE_DAYS:
            reject("活动前同类正常日期覆盖不足")
            continue
        signed_a,signed_b = [a[d]["net_units"] for d in pre],[b[d]["net_units"] for d in pre]
        t0,c0 = mean(signed_a),mean(signed_b)
        t1,c1 = mean(r["net_units"] for r in rows_a),mean(r["net_units"] for r in rows_b)
        effect = relative_change(t0,t1,c0,c1)
        if effect is None:
            reject("前期零基数或过低基数")
            continue
        half = len(pre)//2
        trend = abs((mean(signed_a[half:])-mean(signed_a[:half]))/t0
                    - (mean(signed_b[half:])-mean(signed_b[:half]))/c0)
        if trend > MAX_PRE_TREND_GAP:
            reject("前期趋势明显不平行")
            continue
        target, source = profiles[target_store],profiles[tr["store_id"]]
        age = max(0.,1-sum(abs(target["age_distribution"][key]-source["age_distribution"][key])
                           for key in target["age_distribution"])/200)
        district = float(target["district"]==source["district"])
        prices = min(target["price_high"],source["price_high"])/max(target["price_high"],source["price_high"])
        score = .50*mean(similar_day(row,environment) for row in rows_a)+.20*age+.10*district+.10*prices+.10*float(tr["store_id"]==target_store)
        if score < MIN_SIMILARITY:
            reject("目标经营环境相似度不足")
            continue
        seen.add(tr["cohort"])
        accepted.append({**details,"pre_dates":pre,"treated_pre":signed_a,"control_pre":signed_b,
                         "days":days,"treated_during":[r["net_units"] for r in rows_a],
                         "control_during":[r["net_units"] for r in rows_b],"T0":t0,"T1":t1,"C0":c0,"C1":c1,
                         "rate":effect,"similarity":score,"pre_trend_gap":trend,
                         "reason":"同期对照、价格与正常营业校验通过"})
    return sorted(accepted,key=lambda row:(-row["similarity"],row["activity"])),excluded


def summarize_samples(samples, coverage):
    n = len(samples)
    if n < 3:
        return {"level":"不足","count":n,"quantiles":None,"reasons":["少于3组独立有效对照"]}
    points = [(x["rate"],x["similarity"]) for x in samples]
    bands = {label:weighted_quantile(points,q) for label,q in (("P25",.25),("P50",.50),("P75",.75))}
    spread = bands["P75"]-bands["P25"]
    confidence = n>=8 and coverage>=.8 and mean(x["similarity"] for x in samples)>=.65 and spread<=.40
    return {"level":"较充分" if confidence else "有限","count":n,"quantiles":bands,"spread":spread,
            "mean_similarity":mean(x["similarity"] for x in samples),
            "reasons":["样本数、覆盖、相似度和四分位差达到演示阈值" if confidence else "样本规模、覆盖、相似度或离散度要求谨慎解读"]}
