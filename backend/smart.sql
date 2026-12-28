
CREATE TABLE IF NOT EXISTS smart_runs (
    id TEXT PRIMARY KEY,
    region_id TEXT NOT NULL REFERENCES regions(id),
    store_id TEXT NOT NULL REFERENCES stores(id),
    strategy_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    saved_at TEXT,
    snapshot TEXT NOT NULL,
    analysis TEXT,
    FOREIGN KEY (strategy_id,version) REFERENCES experience_versions(experience_id,version)
);
CREATE INDEX IF NOT EXISTS smart_runs_by_store ON smart_runs(region_id,store_id,saved_at);
