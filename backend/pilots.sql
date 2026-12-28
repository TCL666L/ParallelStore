
CREATE TABLE IF NOT EXISTS verified_pilots (
    id TEXT PRIMARY KEY,
    region_id TEXT NOT NULL REFERENCES regions(id),
    smart_id TEXT REFERENCES smart_runs(id),
    simulation_id TEXT REFERENCES simulations(id),
    strategy_key TEXT,
    experience_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    source_store TEXT NOT NULL REFERENCES stores(id),
    contributor_id TEXT NOT NULL REFERENCES stores(manager_id),
    store_id TEXT NOT NULL REFERENCES stores(id),
    control_id TEXT NOT NULL REFERENCES stores(id),
    sku TEXT NOT NULL REFERENCES enterprise_products(id),
    goal TEXT NOT NULL CHECK (goal IN ('profit','inventory','revenue','traffic')),
    policy TEXT NOT NULL,
    start TEXT NOT NULL,
    end TEXT NOT NULL CHECK (end>=start),
    extra_cents INTEGER CHECK (extra_cents>=0),
    note TEXT NOT NULL,
    data_source TEXT NOT NULL CHECK (data_source IN ('synthetic','operational')),
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL REFERENCES stores(manager_id),
    validation TEXT,
    validated_at TEXT,
    state TEXT CHECK (state IN ('effective','ineffective','insufficient')),
    review_note TEXT,
    reviewed_at TEXT,
    reviewed_by TEXT REFERENCES stores(manager_id),
    CHECK ((smart_id IS NULL) <> (simulation_id IS NULL)),
    CHECK (store_id<>control_id),
    FOREIGN KEY (experience_id,version) REFERENCES experience_versions(experience_id,version),
    UNIQUE (store_id,sku,start,end)
);
CREATE INDEX IF NOT EXISTS verified_pilots_version ON verified_pilots(experience_id,version,reviewed_at);
CREATE INDEX IF NOT EXISTS verified_pilots_region ON verified_pilots(region_id,store_id,start,end);
CREATE TABLE IF NOT EXISTS pilot_nominations (
    pilot_id TEXT PRIMARY KEY REFERENCES verified_pilots(id),
    nominated_at TEXT NOT NULL,
    nominated_by TEXT NOT NULL REFERENCES stores(manager_id),
    amount_cents INTEGER NOT NULL CHECK (amount_cents>0),
    basis_cents INTEGER NOT NULL CHECK (basis_cents>0),
    rate_bp INTEGER NOT NULL,
    cap_cents INTEGER NOT NULL
);
