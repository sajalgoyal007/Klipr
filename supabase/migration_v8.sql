-- Claim-quota + stale-processing recovery. Run once before/with the Render deploy.
begin;

create or replace function public.claim_studio_idea(p_idea_id bigint, p_job_id text, p_limit integer)
returns boolean
language plpgsql
security definer
set search_path = public
as $$
declare
  used integer;
  daily_cap integer;
begin
  perform pg_advisory_xact_lock(783401);

  select count(*) into used
  from public.drafts
  where created_at >= date_trunc('day', now() at time zone 'UTC') at time zone 'UTC'
    and status <> 'rejected';

  daily_cap := least(8, greatest(1, coalesce(p_limit, 8)));
  if used >= daily_cap then
    return false;
  end if;
  if exists (select 1 from public.viral_ideas where status = 'processing') then
    return false;
  end if;

  update public.viral_ideas
  set status = 'processing',
      processing_job_id = p_job_id,
      processing_started_at = now()
  where id = p_idea_id and status = 'queued';

  return found;
end;
$$;

revoke all on function public.claim_studio_idea(bigint, text, integer) from public, anon, authenticated;
grant execute on function public.claim_studio_idea(bigint, text, integer) to service_role;

-- A deploy kills the previous container; any processing row it owned is orphaned.
update public.viral_ideas
set status = case
      when exists (select 1 from public.drafts d where d.idea_id = viral_ideas.id) then 'completed'
      else 'queued'
    end,
    processing_job_id = null,
    processing_started_at = null
where status = 'processing';

commit;
