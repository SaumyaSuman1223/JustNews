# 0020. Supabase keeps the time, GitHub does the work

**Date:** 2026-12-22
**Status:** Accepted

## Context

`ingest.yml` asks GitHub to run it every fifteen minutes and `uptime.yml` every
ten. GitHub started each of them two to four times a day in December 2026. News
was hours old, and the free API was usually asleep when a reader arrived: a
request to `/health` took 32 seconds.

The runner itself is fine. Only its clock is unreliable.

## Decision

The `pg_cron` jobs in Supabase (`infra/supabase/schedule.sql`):

- **Every 30 minutes, start `ingest.yml`** through GitHub's API. The workflow is
  unchanged, including its concurrency group, so two runs never overlap.
- **At 06:07, 14:07 and 22:07 UTC, start `aquila.yml`** (added 23 December
  2026, when GitHub ran the 22:00 edition at 02:03). GitHub's own schedule stays
  as a second chance: an edition that is already out is left alone.
- **Every 10 minutes, look for comments that need review**, and start
  `comment-alert.yml` if there are new ones (added 23 December 2026, ADR 0022).
- **Every 10 minutes, request the API's `/health`**, so Render does not stop it.

GitHub's own schedules stay as a second, independent trigger: if Supabase is
paused, its clock is too.

The GitHub token is fine-grained, for this repository only, with only the
Actions permission, and is kept in Supabase Vault.

A run every 30 minutes stores about 17 articles, fewer than there are feeds, so
each run starts dealing from a different feed.

## Consequences

- One always-on service uses up to 744 of Render's 750 free hours a month. A
  second free service on the same account would exhaust them and stop both.
- `pg_net` writes the request, token included, to a queue table until it is
  sent. Any database login can read it there. The token can only start, stop
  and change the settings of this repository's workflow runs.
- The token expires. News then slows to GitHub's own schedule, and
  `net._http_response` shows 401.
- GitHub disables a scheduled workflow after 60 days without activity in the
  repository, and a disabled workflow cannot be started from outside either.
  `pg_net` cannot send the PUT request that would enable it again.

## Alternatives rejected

- **An outside cron service.** It works, but gives the token to one more company.
- **Requesting `/en`, `/es` and `/hi` every five minutes**, as ADR 0014 suggests,
  to keep the pages warm too. Each refresh reads the ranking pool, vectors
  included, from Supabase, whose free egress is limited. Waking the API removes
  the longest wait without that.
- **Every 15 minutes.** The same 800 articles a day in smaller portions.
