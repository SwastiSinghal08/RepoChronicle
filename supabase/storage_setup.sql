-- Run in Supabase SQL Editor. Creates a PRIVATE bucket for Relate graph archives.
insert into storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
values ('repo-graphs', 'repo-graphs', false, 104857600, array['application/zip'])
on conflict (id) do update set public = false, file_size_limit = 104857600, allowed_mime_types = array['application/zip'];

-- The application server accesses this bucket using SUPABASE_SERVICE_ROLE_KEY.
-- Do not expose that key in browser code. Service-role requests bypass Storage RLS.
-- No anon/authenticated read or write policies are intentionally created: clients
-- cannot access graph archives directly. The FastAPI server checks repository
-- ownership and performs uploads/downloads server-side.
