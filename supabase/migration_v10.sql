-- =============================================================================
-- Klipr · migration_v10 — V2 Cinematic Hindi Storytelling
-- -----------------------------------------------------------------------------
-- Idempotent. Adds provenance metadata and widens constraints for the V2
-- pipeline. No data is deleted or rewritten. Apply in the Supabase SQL editor.
-- =============================================================================

begin;

-- Provenance travel with each idea, draft and QA audit row.
alter table public.viral_ideas    add column if not exists metadata jsonb not null default '{}'::jsonb;
alter table public.drafts         add column if not exists metadata jsonb not null default '{}'::jsonb;
alter table public.controller_logs add column if not exists metadata jsonb not null default '{}'::jsonb;

comment on column public.viral_ideas.metadata is
  'V2 fact-packet summary, source URLs and discovery metadata.';
comment on column public.drafts.metadata is
  'V2 writer/reviewer model, QA mode/score, TTS/image engines and render stats.';
comment on column public.controller_logs.metadata is
  'Structured V2 audit metadata mirrored from drafts for review.';

-- Widen mode enums. Older values stay valid.
do $$
begin
    if exists (select 1 from pg_constraint where conname = 'viral_ideas_video_mode_check') then
        alter table public.viral_ideas drop constraint viral_ideas_video_mode_check;
    end if;
    alter table public.viral_ideas
        add constraint viral_ideas_video_mode_check
        check (video_mode in ('cinematic', 'cinematic_story', 'animated_2d', 'motion_graphics'));

    if exists (select 1 from pg_constraint where conname = 'drafts_video_mode_check') then
        alter table public.drafts drop constraint drafts_video_mode_check;
    end if;
    alter table public.drafts
        add constraint drafts_video_mode_check
        check (video_mode in ('cinematic', 'cinematic_story', 'animated_2d', 'motion_graphics'));

    if exists (select 1 from pg_constraint where conname = 'settings_video_mode_check') then
        alter table public.settings drop constraint settings_video_mode_check;
    end if;
    alter table public.settings
        add constraint settings_video_mode_check
        check (video_mode in ('cinematic', 'cinematic_story', 'animated_2d', 'motion_graphics'));
end $$;

-- V2 discovery sources.
do $$
begin
    if exists (select 1 from pg_constraint where conname = 'viral_ideas_source_type_check') then
        alter table public.viral_ideas drop constraint viral_ideas_source_type_check;
    end if;
    alter table public.viral_ideas
        add constraint viral_ideas_source_type_check
        check (source_type in ('youtube', 'news', 'reddit', 'story_bank', 'hindustan', 'wikipedia'));

    if exists (select 1 from pg_constraint where conname = 'brain_memory_source_type_check') then
        alter table public.brain_memory drop constraint brain_memory_source_type_check;
    end if;
    alter table public.brain_memory
        add constraint brain_memory_source_type_check
        check (source_type in ('youtube', 'news', 'reddit', 'story_bank', 'hindustan', 'wikipedia'));
end $$;

-- Review-only drafts are stored but never scheduled or auto-published.
do $$
begin
    if exists (select 1 from pg_constraint where conname = 'drafts_status_check') then
        alter table public.drafts drop constraint drafts_status_check;
    end if;
    alter table public.drafts
        add constraint drafts_status_check
        check (status in ('review', 'waiting_ok', 'approved', 'scheduled', 'posted', 'rejected'));
end $$;

commit;
