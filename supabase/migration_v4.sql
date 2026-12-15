-- =============================================================================
-- Klipr v4 · Selectable studio format (Dark Cinematic / 2D Animated Puppet)
-- -----------------------------------------------------------------------------
-- Run this once on an existing Klipr project, after supabase/schema.sql (and
-- migration_v2.sql + migration_v3.sql if you are upgrading an older install).
-- It is idempotent: safe to run more than once.
--
-- Adds:
--   • viral_ideas.video_mode  — which renderer should produce this idea
--   • drafts.video_mode       — which renderer produced the draft
--   • settings.video_mode     — default format for new ideas / autopilot
--
-- Allowed values:
--   'cinematic'    → Dark Cinematic Mystery (Pollinations/Wikimedia + Ken Burns)
--   'animated_2d'  → 2D Animated Story (Pillow puppet animator + expressions)
-- =============================================================================

begin;

-- -----------------------------------------------------------------------------
-- 1. Ideas remember the format they were queued with.
-- -----------------------------------------------------------------------------
alter table public.viral_ideas
  add column if not exists video_mode text;

update public.viral_ideas
  set video_mode = 'cinematic'
  where video_mode is null;

alter table public.viral_ideas
  alter column video_mode set default 'cinematic';

alter table public.viral_ideas
  alter column video_mode set not null;

do $$
begin
  if not exists (
    select 1 from pg_constraint
    where conname = 'viral_ideas_video_mode_check'
  ) then
    alter table public.viral_ideas
      add constraint viral_ideas_video_mode_check
      check (video_mode in ('cinematic', 'animated_2d'));
  end if;
end $$;

-- -----------------------------------------------------------------------------
-- 2. Drafts remember which renderer produced them (useful in the studio badge).
-- -----------------------------------------------------------------------------
alter table public.drafts
  add column if not exists video_mode text;

update public.drafts
  set video_mode = 'cinematic'
  where video_mode is null;

alter table public.drafts
  alter column video_mode set default 'cinematic';

alter table public.drafts
  alter column video_mode set not null;

do $$
begin
  if not exists (
    select 1 from pg_constraint
    where conname = 'drafts_video_mode_check'
  ) then
    alter table public.drafts
      add constraint drafts_video_mode_check
      check (video_mode in ('cinematic', 'animated_2d'));
  end if;
end $$;

-- -----------------------------------------------------------------------------
-- 3. Settings hold the default Studio Format for New Idea / autopilot flows.
--    (The dashboard calls this table `settings`; it is the single-row control
--    panel that older docs sometimes label autopilot_settings.)
-- -----------------------------------------------------------------------------
alter table public.settings
  add column if not exists video_mode text;

update public.settings
  set video_mode = 'cinematic'
  where video_mode is null;

alter table public.settings
  alter column video_mode set default 'cinematic';

alter table public.settings
  alter column video_mode set not null;

do $$
begin
  if not exists (
    select 1 from pg_constraint
    where conname = 'settings_video_mode_check'
  ) then
    alter table public.settings
      add constraint settings_video_mode_check
      check (video_mode in ('cinematic', 'animated_2d'));
  end if;
end $$;

-- -----------------------------------------------------------------------------
-- 4. Keep the radar funnel fast when filtering by format.
-- -----------------------------------------------------------------------------
create index if not exists viral_ideas_video_mode_idx
  on public.viral_ideas (video_mode, status, created_at desc);

commit;
