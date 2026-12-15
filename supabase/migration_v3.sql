-- =============================================================================
-- Klipr v3 · Deep Scout funnel + Hindi storytelling
-- -----------------------------------------------------------------------------
-- Run this once on an existing Klipr project, after supabase/schema.sql (and
-- migration_v2.sql if the Central Brain / QA Controller tables are missing).
-- It is idempotent: safe to run more than once.
--
-- Adds:
--   • viral_ideas.story_score  (0–100 viral-story potential from scout.py)
--   • an index so Top-N curation and the dashboard funnel stay fast
-- =============================================================================

begin;

alter table public.viral_ideas
  add column if not exists story_score integer;

update public.viral_ideas
  set story_score = 0
  where story_score is null;

alter table public.viral_ideas
  alter column story_score set default 0;

alter table public.viral_ideas
  alter column story_score set not null;

do $$
begin
  if not exists (
    select 1 from pg_constraint
    where conname = 'viral_ideas_story_score_check'
      and conrelid = 'public.viral_ideas'::regclass
  ) then
    alter table public.viral_ideas
      add constraint viral_ideas_story_score_check
      check (story_score between 0 and 100);
  end if;
end;
$$;

create index if not exists viral_ideas_story_score_idx
  on public.viral_ideas (story_score desc, created_at desc);

comment on column public.viral_ideas.story_score is
  'Deep Scout story potential (0–100). Top 4–5 queued stories per day are produced; the rest are skipped with a Low story score reason.';

commit;
