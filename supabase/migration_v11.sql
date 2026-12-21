-- =============================================================================
-- Klipr migration_v11 — live YouTube stats + publication time
-- -----------------------------------------------------------------------------
-- Idempotent. Adds publication/stats columns to drafts. No RLS changes and no
-- data is deleted or rewritten. Apply in the Supabase SQL editor.
-- =============================================================================

begin;

alter table public.drafts add column if not exists published_at timestamptz;
alter table public.drafts add column if not exists views integer not null default 0;
alter table public.drafts add column if not exists likes integer not null default 0;
alter table public.drafts add column if not exists comments integer not null default 0;
alter table public.drafts add column if not exists youtube_privacy_status text;
alter table public.drafts add column if not exists stats_synced_at timestamptz;

alter table public.settings add column if not exists v2_auto_publish boolean not null default false;

comment on column public.drafts.published_at is
  'Timestamp when the draft was actually published to YouTube.';
comment on column public.drafts.views is 'Live YouTube view count from the videos.list statistics endpoint.';
comment on column public.drafts.likes is 'Live YouTube like count from the videos.list statistics endpoint.';
comment on column public.drafts.comments is 'Live YouTube comment count from the videos.list statistics endpoint.';
comment on column public.drafts.youtube_privacy_status is 'Live YouTube privacyStatus from the videos.list status endpoint.';
comment on column public.drafts.stats_synced_at is 'Last successful live YouTube statistics refresh.';

commit;
