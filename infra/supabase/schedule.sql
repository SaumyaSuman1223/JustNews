-- Starts ingestion every 30 minutes and Aquila three times a day, and keeps the
-- API awake, from Supabase.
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

-- pg_cron records every run and never deletes the record.
select cron.schedule(
  'trim-cron-history',
  '20 3 * * *',
  $job$ delete from cron.job_run_details where end_time < now() - interval '7 days'; $job$
);

select jobname, schedule, active from cron.job order by jobname;
