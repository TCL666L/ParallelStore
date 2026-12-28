
CREATE TABLE IF NOT EXISTS pilot_adoptions (
    id TEXT PRIMARY KEY,
    experience_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    contributor_id TEXT NOT NULL REFERENCES stores(manager_id),
    source_store TEXT NOT NULL REFERENCES stores(id),
    store_id TEXT NOT NULL REFERENCES stores(id),
    sku TEXT NOT NULL REFERENCES enterprise_products(id),
    goal TEXT NOT NULL,
    policy TEXT NOT NULL,
    start TEXT NOT NULL,
    end TEXT NOT NULL,
    adopted_at TEXT NOT NULL,
    recorded_by TEXT NOT NULL REFERENCES stores(manager_id),
    evidence_type TEXT NOT NULL CHECK (evidence_type IN ('prospective','synthetic')),
    version_effective_at TEXT NOT NULL,
    shared_at TEXT,
    smart_id TEXT REFERENCES smart_runs(id),
    simulation_id TEXT REFERENCES simulations(id),
    pilot_id TEXT UNIQUE REFERENCES verified_pilots(id),
    CHECK ((smart_id IS NULL) <> (simulation_id IS NULL)),
    FOREIGN KEY (experience_id,version) REFERENCES experience_versions(experience_id,version),
    UNIQUE (experience_id,version,store_id,sku,start,end)
);
CREATE TABLE IF NOT EXISTS pilot_activity_claims (
    activity_id TEXT PRIMARY KEY REFERENCES enterprise_marketing(id),
    pilot_id TEXT UNIQUE NOT NULL REFERENCES verified_pilots(id),
    bound_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS pilot_evidence_seals (
    pilot_id TEXT PRIMARY KEY REFERENCES verified_pilots(id),
    digest TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS pilot_evidence_history (
    id INTEGER PRIMARY KEY,
    pilot_id TEXT NOT NULL REFERENCES verified_pilots(id),
    prior_validation TEXT NOT NULL,
    prior_digest TEXT,
    prior_validated_at TEXT,
    prior_state TEXT,
    prior_review_note TEXT,
    prior_reviewed_at TEXT,
    prior_reviewed_by TEXT REFERENCES stores(manager_id),
    archived_at TEXT NOT NULL,
    archived_by TEXT NOT NULL REFERENCES stores(manager_id)
);
CREATE INDEX IF NOT EXISTS pilot_evidence_history_pilot ON pilot_evidence_history(pilot_id,id);
