"""Supabase PostgreSQL persistence for RepoChronicle application metadata."""
import os
import re
from typing import Any

import psycopg
from psycopg.rows import dict_row
from fastapi import HTTPException

DATABASE_URL = (
    os.environ.get("DATABASE_URL")
    or os.environ.get("SUPABASE_DB_URL")
    or os.environ.get("SUPABASE_DATABASE_URL")
    or ""
).strip()

def _connect():
    if not DATABASE_URL:
        raise HTTPException(
            status_code=503,
            detail="Database is not configured. Set DATABASE_URL (Supabase PostgreSQL connection string) in Render."
        )
    try:
        return psycopg.connect(DATABASE_URL, row_factory=dict_row, connect_timeout=15, sslmode="require")
    except psycopg.Error as exc:
        # Do not expose connection strings or credentials in API errors/logs.
        raise HTTPException(status_code=503, detail=f"Could not connect to Supabase PostgreSQL ({type(exc).__name__}).")

def sql(query: str, *args: Any, one: bool = False):
    """Small compatibility wrapper for the former SQLite helper."""
    q = query.strip()
    ignore = q.upper().startswith("INSERT OR IGNORE INTO ")
    if ignore:
        q = re.sub(r"(?i)^INSERT\s+OR\s+IGNORE\s+INTO\s+", "INSERT INTO ", q)
        q = q.rstrip().rstrip(";") + " ON CONFLICT DO NOTHING"
    q = q.replace("?", "%s")
    try:
        with _connect() as conn:
            with conn.cursor() as cur:
                cur.execute(q, args)
                if cur.description:
                    rows = cur.fetchall()
                    return (dict(rows[0]) if rows else None) if one else [dict(r) for r in rows]
                return None
    except HTTPException:
        raise
    except psycopg.Error as exc:
        raise HTTPException(status_code=500, detail=f"Database operation failed ({type(exc).__name__}).")

def init_db():
    statements = [
        """CREATE TABLE IF NOT EXISTS users (
            id TEXT PRIMARY KEY,
            email TEXT UNIQUE,
            pw TEXT,
            gh_login TEXT,
            gh_token TEXT,
            created DOUBLE PRECISION
        )""",
        """CREATE TABLE IF NOT EXISTS sessions (
            token TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            created DOUBLE PRECISION NOT NULL
        )""",
        """CREATE INDEX IF NOT EXISTS idx_sessions_user_id ON sessions(user_id)""",
        """CREATE TABLE IF NOT EXISTS repos (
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
        )""",
        """CREATE INDEX IF NOT EXISTS idx_repos_user_created ON repos(user_id, created DESC)""",
        """CREATE TABLE IF NOT EXISTS graph_snapshots (
            id BIGSERIAL PRIMARY KEY,
            repository_id TEXT NOT NULL REFERENCES repos(id) ON DELETE CASCADE,
            storage_path TEXT NOT NULL,
            created_at DOUBLE PRECISION NOT NULL,
            status TEXT NOT NULL DEFAULT 'ready'
        )""",
        """CREATE INDEX IF NOT EXISTS idx_graph_snapshots_repo ON graph_snapshots(repository_id, created_at DESC)""",
    ]
    try:
        with _connect() as conn:
            with conn.cursor() as cur:
                for statement in statements:
                    cur.execute(statement)
    except HTTPException:
        raise
    except psycopg.Error as exc:
        raise HTTPException(status_code=500, detail=f"Could not initialize database schema ({type(exc).__name__}).")
