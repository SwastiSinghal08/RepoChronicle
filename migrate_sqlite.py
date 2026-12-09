"""One-time migration of RepoChronicle SQLite metadata into Supabase PostgreSQL.

Usage:
  DATABASE_URL='postgresql://...' python migrate_sqlite.py ./data/app.db

The script is idempotent for users, sessions, and repositories.
Run it only against a trusted local SQLite backup. It migrates GitHub tokens
because the current GitHub repository-clone flow depends on them.
"""
import os
import sqlite3
import sys
import psycopg
from database import init_db
from psycopg.rows import dict_row

DATABASE_URL = (os.getenv("DATABASE_URL") or os.getenv("SUPABASE_DB_URL") or os.getenv("SUPABASE_DATABASE_URL") or "").strip()
if not DATABASE_URL:
    raise SystemExit("Set DATABASE_URL (Supabase PostgreSQL connection string) first.")
if len(sys.argv) != 2:
    raise SystemExit("Usage: python migrate_sqlite.py path/to/app.db")

init_db()
source = sqlite3.connect(sys.argv[1])
source.row_factory = sqlite3.Row

with psycopg.connect(DATABASE_URL, row_factory=dict_row, sslmode="require") as pg:
    with pg.cursor() as cur:
        users = source.execute("SELECT id,email,pw,gh_login,gh_token,created FROM users").fetchall()
        for r in users:
            cur.execute("""
                INSERT INTO users(id,email,pw,gh_login,gh_token,created)
                VALUES(%s,%s,%s,%s,%s,%s)
                ON CONFLICT(id) DO UPDATE SET
                  email=EXCLUDED.email, gh_login=EXCLUDED.gh_login,
                  gh_token=EXCLUDED.gh_token
            """, tuple(r))

        sessions = source.execute("SELECT token,user_id,created FROM sessions").fetchall()
        for r in sessions:
            cur.execute("""
                INSERT INTO sessions(token,user_id,created) VALUES(%s,%s,%s)
                ON CONFLICT(token) DO NOTHING
            """, tuple(r))

        repos = source.execute("""
            SELECT id,user_id,url,name,owner,status,stage,progress,error,stats,
                   language,branch,analyzed,created FROM repos
        """).fetchall()
        for r in repos:
            cur.execute("""
                INSERT INTO repos(id,user_id,url,name,owner,status,stage,progress,error,
                                  stats,language,branch,analyzed,created)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT(id) DO UPDATE SET
                  user_id=EXCLUDED.user_id, url=EXCLUDED.url, name=EXCLUDED.name,
                  owner=EXCLUDED.owner, status=EXCLUDED.status, stage=EXCLUDED.stage,
                  progress=EXCLUDED.progress, error=EXCLUDED.error, stats=EXCLUDED.stats,
                  language=EXCLUDED.language, branch=EXCLUDED.branch,
                  analyzed=EXCLUDED.analyzed
            """, tuple(r))
print(f"Migration complete: {len(users)} users, {len(sessions)} sessions, {len(repos)} repositories.")
