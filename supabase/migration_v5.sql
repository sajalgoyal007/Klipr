-- =============================================================================
-- Klipr v5 · Optional custom voiceover for the 2D katha format
-- -----------------------------------------------------------------------------
-- Run this once on an existing Klipr project, after supabase/schema.sql (and
-- migration_v2.sql + migration_v3.sql + migration_v4.sql if you are upgrading
-- an older install). It is idempotent: safe to run more than once.
--
-- Adds:
--   • viral_ideas.voiceover_url — public URL of an optional uploaded .mp3/.wav
--     katha voiceover; when present the producer renders against it and
--     Whisper re-times the scenes to the real audio.
--   • storage bucket "voiceovers" — public, audio-only, written with the
--     service role key (the existing "drafts" bucket only allows video/mp4).
-- =============================================================================

begin;

-- -----------------------------------------------------------------------------
-- 1. Ideas can carry an uploaded voiceover URL.
-- -----------------------------------------------------------------------------
alter table public.viral_ideas
  add column if not exists voiceover_url text;

comment on column public.viral_ideas.voiceover_url is
  'Optional public URL of an uploaded katha voiceover (mp3/wav). Used only by the 2D animated renderer.';

-- -----------------------------------------------------------------------------
-- 2. Public storage bucket for audio uploads.
-- -----------------------------------------------------------------------------
insert into storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
values (
  'voiceovers',
  'voiceovers',
  true,
  20971520, -- 20 MB
  array[
    'audio/mpeg', 'audio/mp3', 'audio/wav', 'audio/x-wav', 'audio/wave',
    'audio/ogg', 'audio/mp4', 'audio/x-m4a', 'audio/flac', 'audio/x-flac'
  ]::text[]
)
on conflict (id) do update set
  public = excluded.public,
  file_size_limit = excluded.file_size_limit,
  allowed_mime_types = excluded.allowed_mime_types;

-- Objects are written only with the service role key; no anon policies are
-- granted. Reads are public so the Python worker can download the file.

commit;
