-- Autonomous Studio: run once in the Supabase SQL Editor before deploying.
begin;
alter table public.settings drop constraint if exists settings_daily_limit_check;
alter table public.settings add constraint settings_daily_limit_check check (daily_limit between 1 and 8);
alter table public.settings alter column daily_limit set default 8;
alter table public.settings alter column mode set default 'autopilot';
alter table public.settings add column if not exists auto_publish boolean not null default true;
update public.settings set daily_limit = 8, mode = 'autopilot', auto_publish = true where id = 1;
alter table public.viral_ideas add column if not exists processing_job_id text;
alter table public.viral_ideas add column if not exists processing_started_at timestamptz;
alter table public.drafts add column if not exists publication_claim text;

-- Serialize capacity reservation across API jobs and local workers.
create or replace function public.claim_studio_idea(p_idea_id bigint, p_job_id text, p_limit integer)
returns boolean language plpgsql security definer set search_path = public as $$
declare used integer;
begin
  perform pg_advisory_xact_lock(783401);
  select count(*) into used from drafts where created_at >= date_trunc('day', now() at time zone 'UTC') at time zone 'UTC' and status <> 'rejected';
  if used >= least(8, greatest(1, p_limit)) or exists(select 1 from viral_ideas where status = 'processing') then return false; end if;
  update viral_ideas set status = 'processing', processing_job_id = p_job_id, processing_started_at = now()
    where id = p_idea_id and status = 'queued';
  return found;
end $$;
revoke all on function public.claim_studio_idea(bigint,text,integer) from public, anon, authenticated;
grant execute on function public.claim_studio_idea(bigint,text,integer) to service_role;

insert into storage.buckets (id,name,public,file_size_limit,allowed_mime_types)
values ('klipr-renders','klipr-renders',true,104857600,array['video/mp4'])
on conflict (id) do update set public = true;
commit;
