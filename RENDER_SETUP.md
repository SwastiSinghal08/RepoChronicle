# Render + Supabase persistence setup

## Required Render environment variables

Keep your existing Supabase Auth and Storage variables, and add the PostgreSQL connection string:

- `DATABASE_URL` = Supabase PostgreSQL connection string (use the URI/connection-string format)
- `SUPABASE_URL` = Supabase project URL
- `SUPABASE_ANON_KEY` = Supabase publishable/anon key (used by existing email/password Auth)
- `SUPABASE_SERVICE_ROLE_KEY` = Supabase service-role secret (server only; required for private graph Storage)
- `SUPABASE_STORAGE_BUCKET` = `repo-graphs`
- `BASE_URL` = your public Render service URL, e.g. `https://your-service.onrender.com`
- `COOKIE_SECURE` = `1`
- Keep your existing `GITHUB_CLIENT_ID` and `GITHUB_CLIENT_SECRET`

The backend also accepts the connection string under `SUPABASE_DB_URL` or
`SUPABASE_DATABASE_URL`, but `DATABASE_URL` is the recommended name.

Never put the PostgreSQL connection string, service-role key, or GitHub client secret
in frontend JavaScript, a committed `.env` file, or a public repository.

## Deploy

1. In Render, open the RepoChronicle Web Service → Environment.
2. Add `DATABASE_URL` with the Supabase PostgreSQL URI. Do not add quotation marks.
3. Confirm the existing Supabase URL, anon key, service-role key, and bucket variables are present.
4. Commit and push the updated project files. Render will redeploy.
5. On startup, `database.py` creates the application tables if they do not exist.
6. Test `/api/health`, then sign up/log in and add a test repository.

## Existing SQLite migration

`migrate_sqlite.py` can copy `users`, `sessions`, and `repos` from a SQLite backup
into the PostgreSQL database. Run it from a trusted machine with `DATABASE_URL`
set, passing the path to `app.db`.

The `app.db` included in the uploaded ZIP contains 0 users, 0 sessions, and 1
public demo repository. It does not contain the live Render account records.
If the live Render instance has a different SQLite database, export that database
before retiring it and migrate that export. Existing `rc_session` cookies are
not guaranteed to remain valid after migration if their rows were not copied.

## Graph storage

`storage.py` stores each graph archive in the private `repo-graphs` bucket at:

`<user_id>/<repository_id>/graph.zip`

The backend restores that archive into Render's temporary `DATA_DIR/graphs`
workspace when a repository is opened. Graph snapshots are indexed in the
`graph_snapshots` PostgreSQL table. PostgreSQL stores metadata; Storage stores
the actual Relate graph archive.
