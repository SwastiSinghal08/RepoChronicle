-- RepoChronicle application metadata schema.
-- The same schema is initialized automatically by database.py on FastAPI startup.

CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    email TEXT UNIQUE,
    pw TEXT,
    gh_login TEXT,
    gh_token TEXT,
    created DOUBLE PRECISION
);

CREATE TABLE IF NOT EXISTS sessions (
    token TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created DOUBLE PRECISION NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sessions_user_id ON sessions(user_id);

CREATE TABLE IF NOT EXISTS repos (
    id TEXT PRIMARY KEY,
    user_id TEXT REFERENCES users(id) ON DELETE CASCADE,
    url TEXT NOT NULL,
    name TEXT NOT NULL,
    owner TEXT NOT NULL,
    status TEXT NOT NULL,
    stage TEXT,
    progress INTEGER DEFAULT 0,
    error TEXT,
    stats TEXT,
    language TEXT,
    branch TEXT,
    analyzed DOUBLE PRECISION,
    created DOUBLE PRECISION NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_repos_user_created ON repos(user_id, created DESC);

CREATE TABLE IF NOT EXISTS graph_snapshots (
    id BIGSERIAL PRIMARY KEY,
    repository_id TEXT NOT NULL REFERENCES repos(id) ON DELETE CASCADE,
    storage_path TEXT NOT NULL,
    created_at DOUBLE PRECISION NOT NULL,
    status TEXT NOT NULL DEFAULT 'ready'
);
CREATE INDEX IF NOT EXISTS idx_graph_snapshots_repo
    ON graph_snapshots(repository_id, created_at DESC);
