
CREATE TABLE IF NOT EXISTS enterprise_dataset (
    id INTEGER PRIMARY KEY CHECK (id=1),
    first_day TEXT NOT NULL, last_day TEXT NOT NULL,
    data_source TEXT NOT NULL CHECK (data_source='synthetic')
);
CREATE TABLE IF NOT EXISTS enterprise_stores (
    store_id TEXT PRIMARY KEY REFERENCES stores(id),
    city TEXT NOT NULL, location TEXT NOT NULL, district TEXT NOT NULL,
    area_sqm INTEGER NOT NULL CHECK (area_sqm>0),
    audience TEXT NOT NULL, age_distribution TEXT NOT NULL,
    preferences TEXT NOT NULL, price_low INTEGER NOT NULL, price_high INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS enterprise_products (
    id TEXT PRIMARY KEY, name TEXT NOT NULL,
    category TEXT NOT NULL UNIQUE, category_name TEXT NOT NULL,
    list_cents INTEGER NOT NULL CHECK (list_cents>0),
    cost_cents INTEGER NOT NULL CHECK (cost_cents>=0),
    seasons TEXT NOT NULL, lifecycle TEXT NOT NULL,
    broken_sizes INTEGER NOT NULL CHECK (broken_sizes IN (0,1))
);
CREATE TABLE IF NOT EXISTS enterprise_calendar (
    day TEXT PRIMARY KEY, weekday INTEGER NOT NULL CHECK (weekday BETWEEN 1 AND 7),
    month INTEGER NOT NULL CHECK (month BETWEEN 1 AND 12), season TEXT NOT NULL,
    day_type TEXT NOT NULL CHECK (day_type IN ('workday','weekend','holiday')),
    holiday TEXT, statutory INTEGER NOT NULL, calendar_verified INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS enterprise_weather (
    city TEXT NOT NULL, day TEXT NOT NULL REFERENCES enterprise_calendar(day),
    weather TEXT NOT NULL, temperature REAL NOT NULL, rain_mm REAL NOT NULL CHECK (rain_mm>=0),
    PRIMARY KEY (city,day)
);
CREATE TABLE IF NOT EXISTS enterprise_store_days (
    store_id TEXT NOT NULL REFERENCES enterprise_stores(store_id),
    day TEXT NOT NULL REFERENCES enterprise_calendar(day),
    footfall INTEGER NOT NULL CHECK (footfall>=0),
    buyers INTEGER NOT NULL CHECK (buyers BETWEEN 0 AND footfall),
    anomaly TEXT, PRIMARY KEY (store_id,day)
);
CREATE TABLE IF NOT EXISTS enterprise_product_days (
    store_id TEXT NOT NULL, day TEXT NOT NULL, product_id TEXT NOT NULL REFERENCES enterprise_products(id),
    opening INTEGER NOT NULL CHECK (opening>=0), replenished INTEGER NOT NULL CHECK (replenished>=0),
    units INTEGER NOT NULL CHECK (units BETWEEN 0 AND opening+replenished),
    returns INTEGER NOT NULL CHECK (returns BETWEEN 0 AND units),
    closing INTEGER NOT NULL CHECK (closing=opening+replenished-units+returns),
    list_cents INTEGER NOT NULL CHECK (list_cents>0), price_cents INTEGER NOT NULL CHECK (price_cents>0),
    cost_cents INTEGER NOT NULL CHECK (cost_cents>=0),
    revenue_cents INTEGER GENERATED ALWAYS AS ((units-returns)*price_cents) STORED,
    profit_cents INTEGER GENERATED ALWAYS AS ((units-returns)*(price_cents-cost_cents)) STORED,
    stockout INTEGER NOT NULL CHECK (stockout IN (0,1)), anomaly TEXT,
    PRIMARY KEY (store_id,day,product_id),
    FOREIGN KEY (store_id,day) REFERENCES enterprise_store_days(store_id,day)
);
CREATE INDEX IF NOT EXISTS enterprise_sku_history ON enterprise_product_days(store_id,product_id,day);
CREATE TABLE IF NOT EXISTS enterprise_strategy_versions (
    id TEXT NOT NULL, version INTEGER NOT NULL,
    available_from TEXT NOT NULL, title TEXT NOT NULL, strategy_type TEXT NOT NULL,
    action TEXT NOT NULL, discount_pct INTEGER, markdown_cents INTEGER,
    conditions TEXT NOT NULL, PRIMARY KEY (id,version),
    CHECK (discount_pct IS NULL OR discount_pct BETWEEN 1 AND 99),
    CHECK (markdown_cents IS NULL OR markdown_cents>0),
    CHECK (discount_pct IS NULL OR markdown_cents IS NULL)
);
CREATE TABLE IF NOT EXISTS enterprise_marketing (
    id TEXT PRIMARY KEY, store_id TEXT NOT NULL REFERENCES enterprise_stores(store_id),
    product_id TEXT NOT NULL REFERENCES enterprise_products(id),
    strategy_id TEXT NOT NULL, version INTEGER NOT NULL,
    starts_on TEXT NOT NULL, ends_on TEXT NOT NULL CHECK (ends_on>=starts_on),
    implemented INTEGER NOT NULL CHECK (implemented IN (0,1)),
    concurrent INTEGER NOT NULL CHECK (concurrent IN (0,1)),
    extra_cost_cents INTEGER NOT NULL CHECK (extra_cost_cents>=0),
    cohort TEXT, FOREIGN KEY (strategy_id,version) REFERENCES enterprise_strategy_versions(id,version)
);
CREATE INDEX IF NOT EXISTS enterprise_marketing_history ON enterprise_marketing(store_id,starts_on,ends_on);
CREATE TABLE IF NOT EXISTS experience_sharing (
    experience_id TEXT NOT NULL, version INTEGER NOT NULL,
    approved_at TEXT NOT NULL, PRIMARY KEY (experience_id,version),
    FOREIGN KEY (experience_id,version) REFERENCES experience_versions(experience_id,version)
);
CREATE TABLE IF NOT EXISTS experience_history_links (
    experience_id TEXT NOT NULL, version INTEGER NOT NULL,
    store_id TEXT NOT NULL REFERENCES enterprise_stores(store_id),
    product_id TEXT NOT NULL REFERENCES enterprise_products(id),
    starts_on TEXT NOT NULL, ends_on TEXT NOT NULL CHECK (ends_on>=starts_on),
    PRIMARY KEY (experience_id,version),
    FOREIGN KEY (experience_id,version) REFERENCES experience_versions(experience_id,version)
);
