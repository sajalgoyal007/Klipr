-- =============================================================================
-- Klipr v6 · Third studio format (Motion Graphics)
-- -----------------------------------------------------------------------------
-- Run this once on an existing Klipr project, after schema.sql and
-- migration_v2.sql → migration_v5.sql. It is idempotent: safe to run more than
-- once.
--
-- Allowed studio formats become:
--   'cinematic'        → Dark Cinematic Mystery (scene plates + Ken Burns)
--   'animated_2d'      → 2D Vector Katha (illustrated SVG characters, lip-sync)
--   'motion_graphics'  → Motion Graphics (animated UI cards + kinetic type)
--
-- This migration only widens the existing CHECK constraints. Defaults stay
-- 'cinematic', so older rows and clients keep working unchanged.
-- =============================================================================

begin;

-- -----------------------------------------------------------------------------
-- 1. Drop the old two-value constraints so the table can be repaired and the
--    wider three-value constraints can be validated afterwards.
-- -----------------------------------------------------------------------------
alter table public.viral_ideas
  drop constraint if exists viral_ideas_video_mode_check;

alter table public.drafts
  drop constraint if exists drafts_video_mode_check;

alter table public.settings
  drop constraint if exists settings_video_mode_check;

-- -----------------------------------------------------------------------------
-- 2. Repair any legacy value outside the new set BEFORE the constraints are
--    added, otherwise ADD CONSTRAINT fails on a drifted project.
-- -----------------------------------------------------------------------------
update public.viral_ideas
  set video_mode = 'cinematic'
  where video_mode not in ('cinematic', 'animated_2d', 'motion_graphics');

update public.drafts
  set video_mode = 'cinematic'
  where video_mode not in ('cinematic', 'animated_2d', 'motion_graphics');

update public.settings
  set video_mode = 'cinematic'
  where video_mode not in ('cinematic', 'animated_2d', 'motion_graphics');

-- -----------------------------------------------------------------------------
-- 3. viral_ideas — which renderer should produce this idea.
-- -----------------------------------------------------------------------------
alter table public.viral_ideas
  add constraint viral_ideas_video_mode_check
  check (video_mode in ('cinematic', 'animated_2d', 'motion_graphics'));

-- -----------------------------------------------------------------------------
-- 4. drafts — which renderer produced the draft (shown in the studio badge).
-- -----------------------------------------------------------------------------
alter table public.drafts
  add constraint drafts_video_mode_check
  check (video_mode in ('cinematic', 'animated_2d', 'motion_graphics'));

-- -----------------------------------------------------------------------------
-- 5. settings — default Studio Format for new ideas / autopilot.
-- -----------------------------------------------------------------------------
alter table public.settings
  add constraint settings_video_mode_check
  check (video_mode in ('cinematic', 'animated_2d', 'motion_graphics'));

commit;
