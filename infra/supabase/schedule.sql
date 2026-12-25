-- Starts ingestion every 30 minutes and Aquila three times a day, keeps the API
-- awake, and says when a comment needs review, from Supabase.
-- Why, and what was rejected: docs/decisions/0020-supabase-keeps-time.md.
--
-- Before running this in the Supabase SQL editor, save a GitHub token in
-- Vault under the name github_actions_token (docs/runbook.md, "The schedule").
-- Never paste the token here or into the editor: queries are kept in history.
--
-- Safe to run again: a job with the same name is replaced.

do $check$
begin
  if not exists (
    select 1 from vault.decrypted_secrets where name = 'github_actions_token'
  ) then
    raise exception 'Save the GitHub token in Vault as github_actions_token first';
  end if;
end
$check$;

create extension if not exists pg_cron with schema pg_catalog;
create extension if not exists pg_net;

-- The same thing as pressing "Run workflow" on the ingest workflow.
select cron.schedule(
  'ingest',
  '5,35 * * * *',
  $job$
  select net.http_post(
    url := 'https://api.github.com/repos/SaumyaSuman1223/JustNews/actions/workflows/ingest.yml/dispatches',
    body := '{"ref": "main", "inputs": {"command": "run"}}'::jsonb,
    headers := jsonb_build_object(
      'Accept', 'application/vnd.github+json',
      'Authorization', 'Bearer ' || (
        select decrypted_secret from vault.decrypted_secrets
        where name = 'github_actions_token'
      ),
      'Content-Type', 'application/json',
      'User-Agent', 'justnews-schedule'
    ),
    timeout_milliseconds := 15000
  );
  $job$
);

-- The Aquila editions, on time: GitHub's own schedule has started them up to
-- six hours late. That schedule stays as a second chance; an edition that is
-- already out is left alone.
select cron.schedule(
  'aquila',
  '7 6,14,22 * * *',
  $job$
  select net.http_post(
    url := 'https://api.github.com/repos/SaumyaSuman1223/JustNews/actions/workflows/aquila.yml/dispatches',
    body := '{"ref": "main"}'::jsonb,
    headers := jsonb_build_object(
      'Accept', 'application/vnd.github+json',
      'Authorization', 'Bearer ' || (
        select decrypted_secret from vault.decrypted_secrets
        where name = 'github_actions_token'
      ),
      'Content-Type', 'application/json',
      'User-Agent', 'justnews-schedule'
    ),
    timeout_milliseconds := 15000
  );
  $job$
);

-- Render stops a free service after 15 idle minutes. /health never touches
-- the database, so this costs no Supabase egress.
select cron.schedule(
  'keep-api-awake',
  '*/10 * * * *',
  $job$
  select net.http_get(
    url := 'https://justnews-api.onrender.com/health',
    timeout_milliseconds := 60000
  );
  $job$
);

-- An email when a comment is reported or held: this starts a workflow that fails
-- on purpose, and GitHub emails its owner. Each run looks at one whole ten
-- minutes that ended at least two minutes ago, so nothing is announced twice or
-- missed for being saved as the clock turned. At 03:32 UTC (09:02 in India) it
-- also speaks up if anything at all is still waiting.
select cron.schedule(
  'comment-alert',
  '2-59/10 * * * *',
  $job$
  select net.http_post(
    url := 'https://api.github.com/repos/SaumyaSuman1223/JustNews/actions/workflows/comment-alert.yml/dispatches',
    body := '{"ref": "main"}'::jsonb,
    headers := jsonb_build_object(
      'Accept', 'application/vnd.github+json',
      'Authorization', 'Bearer ' || (
        select decrypted_secret from vault.decrypted_secrets
        where name = 'github_actions_token'
      ),
      'Content-Type', 'application/json',
      'User-Agent', 'justnews-schedule'
    ),
    timeout_milliseconds := 15000
  )
  where exists (
    select 1
    from public.comments c
    left join public.comment_reports r on r.comment_id = c.id and r.reviewed_at is null
    where (c.status = 'held' or (c.status = 'visible' and r.id is not null))
      and (
        to_char(now() at time zone 'utc', 'HH24:MI') between '03:30' and '03:39'
        or date_bin('10 minutes', greatest(c.created_at, c.edited_at, r.created_at), 'epoch')
          = date_bin('10 minutes', now(), 'epoch') - interval '10 minutes'
      )
  );
  $job$
);

-- pg_cron records every run and never deletes the record.
select cron.schedule(
  'trim-cron-history',
  '20 3 * * *',
  $job$ delete from cron.job_run_details where end_time < now() - interval '7 days'; $job$
);

select jobname, schedule, active from cron.job order by jobname;
