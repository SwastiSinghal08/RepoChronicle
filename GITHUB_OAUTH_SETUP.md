# RepoChronicle GitHub sign-in (Supabase OAuth)

This update uses the GitHub provider configured in Supabase Auth. The GitHub OAuth Client ID and Secret stay in Supabase; do not put them in frontend code or in the RepoChronicle `.env`.

## Supabase configuration
1. Authentication → Providers → GitHub: enable the provider and save the GitHub Client ID and Client Secret.
2. Authentication → URL Configuration: set Site URL to the deployed RepoChronicle origin. Add `http://localhost:8000/` and the production origin (for example `https://your-domain.example/`) to Redirect URLs.
3. In GitHub Developer Settings → OAuth App, set its Authorization callback URL to the callback URL shown by Supabase under the GitHub provider settings.

## RepoChronicle environment
Set these server-side values:

```env
SUPABASE_URL=https://YOUR_PROJECT_REF.supabase.co
SUPABASE_ANON_KEY=YOUR_SUPABASE_PUBLISHABLE_OR_ANON_KEY
BASE_URL=http://localhost:8000
COOKIE_SECURE=0
```

For production, set `BASE_URL` to the public HTTPS origin and `COOKIE_SECURE=1`. The Supabase service-role key is not needed for OAuth sign-in itself; keep it server-only for the private graph-storage operations.

## What changed
- `/auth/github` redirects to Supabase Auth with `provider=github`.
- Supabase returns the access token to the RepoChronicle origin. The existing frontend callback posts it to `/api/auth/session`; FastAPI validates it against Supabase before creating the RepoChronicle session cookie.
- GitHub profile name is read from Supabase user metadata for the workspace label. The provider token is retained server-side when Supabase returns it, allowing the existing private-repository clone flow to use the GitHub `repo` scope.
- The supplied R artwork is now used in the landing page, signup/login page, and dashboard/sidebar logo.

Note: this implements GitHub sign-in. It does not automatically provide a GitHub access token with private-repository permissions. If private repository cloning is needed, configure a separate GitHub App/OAuth connection for repository access.
