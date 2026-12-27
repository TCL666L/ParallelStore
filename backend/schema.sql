CREATE TABLE IF NOT EXISTS regions (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    climate TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS stores (
    id TEXT PRIMARY KEY,
    region_id TEXT NOT NULL REFERENCES regions(id),
    name TEXT NOT NULL,
    manager_id TEXT NOT NULL UNIQUE,
    manager_name TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS experiences (
    id TEXT PRIMARY KEY,
    region_id TEXT NOT NULL REFERENCES regions(id),
    store_id TEXT NOT NULL REFERENCES stores(id),
    manager_id TEXT NOT NULL REFERENCES stores(manager_id),
    current_version INTEGER NOT NULL CHECK (current_version > 0),
    is_demo INTEGER NOT NULL CHECK (is_demo IN (0, 1)),
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS experiences_by_region ON experiences(region_id, store_id);
CREATE TABLE IF NOT EXISTS experience_versions (
    experience_id TEXT NOT NULL REFERENCES experiences(id),
    version INTEGER NOT NULL CHECK (version > 0),
    data TEXT NOT NULL,
    transcript TEXT NOT NULL,
    provenance TEXT NOT NULL CHECK (provenance IN ('ai','manual','demo')),
    category TEXT NOT NULL,
    supports_simulation INTEGER NOT NULL CHECK(supports_simulation IN (0,1)),
    verification TEXT NOT NULL DEFAULT '待验证',
    updated_at TEXT NOT NULL,
    PRIMARY KEY (experience_id, version)
);
CREATE TABLE IF NOT EXISTS drafts (
    id TEXT PRIMARY KEY,
    scope TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('open','busy','review','confirmed','cancelled')),
    revision INTEGER NOT NULL DEFAULT 0,
    questions INTEGER NOT NULL DEFAULT 0 CHECK (questions BETWEEN 0 AND 2),
    transcript TEXT NOT NULL DEFAULT '[]',
    data TEXT,
    issues TEXT NOT NULL DEFAULT '[]',
    provenance TEXT NOT NULL CHECK (provenance IN ('ai','manual')),
    experience_id TEXT REFERENCES experiences(id),
    base_version INTEGER,
    busy_until REAL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS initialization (
    name TEXT PRIMARY KEY,
    done_at TEXT NOT NULL
);


CREATE TABLE IF NOT EXISTS simulations (
    id TEXT PRIMARY KEY,
    region_id TEXT NOT NULL REFERENCES regions(id),
    fingerprint TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    input TEXT NOT NULL,
    result TEXT NOT NULL,
    analysis TEXT
);
CREATE INDEX IF NOT EXISTS simulations_region ON simulations(region_id, created_at);
CREATE TABLE IF NOT EXISTS simulation_strategies (
    simulation_id TEXT NOT NULL REFERENCES simulations(id),
    experience_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    PRIMARY KEY (simulation_id, experience_id),
    FOREIGN KEY (experience_id, version) REFERENCES experience_versions(experience_id, version)
);
CREATE TABLE IF NOT EXISTS simulation_analyses (
    fingerprint TEXT PRIMARY KEY,
    data TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS pilots (
    id TEXT PRIMARY KEY,
    region_id TEXT NOT NULL REFERENCES regions(id),
    simulation_id TEXT NOT NULL REFERENCES simulations(id),
    experience_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    store_id TEXT NOT NULL REFERENCES stores(id),
    start TEXT NOT NULL,
    end TEXT NOT NULL,
    created_at TEXT NOT NULL,
    outcome TEXT,
    state TEXT NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','effective','ineffective','insufficient')),
    review_note TEXT,
    reviewed_by TEXT REFERENCES stores(manager_id),
    nominated_at TEXT,
    FOREIGN KEY (experience_id, version) REFERENCES experience_versions(experience_id, version),
    UNIQUE (region_id, experience_id, version, store_id, start, end)
);
