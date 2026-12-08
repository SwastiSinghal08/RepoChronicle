# RepoChronicle

Codebase intelligence: connect a GitHub repository, build a Relate knowledge graph, explore dependencies/history/ownership, and ask repository-grounded questions.

## Local setup

```bash
python -m venv .venv
# activate the environment, then:
pip install -r requirements.txt
uvicorn server:app --host 0.0.0.0 --port 8000 --reload
```

Open http://localhost:8000. The demo repository is analyzed on first start.

## Supabase setup (email verification + persistent graph archives)

1. Create a Supabase project.
2. In Authentication → Providers → Email, enable email/password and keep **Confirm email** enabled.
3. In Authentication → URL Configuration, set Site URL to your deployed `BASE_URL` and add the exact redirect URL `https://YOUR-DOMAIN/` to the allowed redirect URLs.
4. Run [`supabase/storage_setup.sql`](supabase/storage_setup.sql) in the Supabase SQL Editor. This creates a **private** `repo-graphs` Storage bucket.
5. Set `SUPABASE_URL`, `SUPABASE_ANON_KEY`, `SUPABASE_SERVICE_ROLE_KEY`, and `SUPABASE_STORAGE_BUCKET=repo-graphs` in the hosting provider's secret/environment settings.
6. Never put the service-role key in frontend JavaScript or commit it to Git.

Email signup uses Supabase Auth. Users receive a verification email and cannot log in until the email is confirmed. Set your Supabase email SMTP provider for production deliverability; the built-in test email service has sending limits.

The server archives each Relate `.rl` store and uploads it to the private bucket under an owner/repository-specific object path. When the app needs a graph after a restart, it downloads and restores that archive server-side. Graph objects are never exposed through public URLs.

## Important hosting persistence note

Supabase Storage persists the Relate graph archives. The current app still keeps account-session and repository-job metadata in SQLite at `DATA_DIR/app.db`. Therefore, mount a persistent disk at `/data` and set `DATA_DIR=/data` when deploying this version. If your host has an ephemeral filesystem and no persistent disk, the SQLite user/repository metadata will be lost on restart even though the graph archives remain in Supabase. Moving that metadata to Supabase Postgres is a separate migration.

## GitHub OAuth (optional)

Create a GitHub OAuth App and set `GITHUB_CLIENT_ID` and `GITHUB_CLIENT_SECRET`. Callback URL: `https://YOUR-DOMAIN/auth/github/callback`. This is used to access private repositories; public repositories can be analyzed without GitHub OAuth.

## LLM

Users can configure an OpenAI-compatible or Anthropic API key in the app's AI settings. Do not commit API keys. Disable local LLM endpoints in production with `ALLOW_LOCAL_LLM=0`.

## Deployment

Use Docker or a Python host with Git installed. Run **one Uvicorn worker** because the current Relate connection manager and background job runner are process-local. Mount persistent storage at `/data`. Copy `.env.example` values into your host's environment settings; never commit the real `.env`.
