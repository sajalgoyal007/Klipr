begin;
alter table public.settings add column if not exists youtube_oauth_json jsonb not null default '{}'::jsonb;
alter table public.settings enable row level security;
-- Settings includes OAuth material: only trusted server-side service clients.
revoke all privileges on table public.settings from public, anon, authenticated;
grant all privileges on table public.settings to service_role;
commit;
