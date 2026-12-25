# Runbook

Fill a section in the moment something breaks, while you still remember.

## How to tell it's healthy

| Check | Healthy | Command |
|---|---|---|
| API process | `{"status":"ok"}` | `curl $API/health` |
| API + database | `{"status":"ready","database":"ok"}` | `curl $API/health/ready` |
| Corpus is fresh | newest article under ~30 min old | `make stats` |
| Ingestion is running | a row in the last 15 min with `feeds_failed` low | `select * from ingest_runs order by started_at desc limit 5;` |
| Storage headroom | `free_tier_fraction` below 0.7 | `make prune` |
| GNews budget | `gnews_calls_remaining_today` above 0 | `make stats` |

`/health` and `/health/ready` are deliberately different. Liveness probes must
hit `/health`, which never touches the database — otherwise a database
outage makes the orchestrator kill healthy containers and a degradation
becomes an outage.

### Uptime monitoring

`.github/workflows/uptime.yml` checks `/health`, `/health/ready` and the web
app every 15 minutes and fails the run (a GitHub Actions failure
notification, no external service) when any of them don't come back healthy.
Its whole marginal value is the API process and the web app — `ingest.yml`
already fails loudly whenever Supabase itself is unreachable, since it's on
the request path of every ingestion run, so this workflow is not also
watching the database on its own account.

Two things worth knowing before trusting it:

- **GitHub disables a scheduled workflow after 60 days with no commits to the
  repo.** A quiet monitor is not the same as a healthy one — if nobody has
  pushed in two months, check `Actions` → `uptime` is still listed as
  scheduled, not just check that it hasn't failed.
- It needs `STAGING_API_URL` (a secret) and `SITE_URL` (a variable, though a
  secret of that name also works) in the repo's Actions settings. Its first
  step, "Settings are set", fails with the name of whichever is missing, so
  a missing setting no longer reads like an outage.

### The schedule
Supabase starts ingestion every 30 minutes and Aquila at each edition's hour,
keeps the API awake, and starts the comment alert (ADR 0020).
To set it up, or to replace an expired token:

1. GitHub → Settings → Developer settings → Fine-grained tokens. Repository
   access: this repository only. Permissions: Actions, read and write. Nothing
   else.
2. Supabase → Vault: save it as `github_actions_token`, or edit the one there.
3. First time only: run `infra/supabase/schedule.sql` in the SQL editor.

To check it, run `select created, status_code, error_msg from
net._http_response order by created desc limit 10;`. Responses are kept for six
hours. 200 and 204 are successes; 401 is an expired token; 403 is a token
without the Actions permission, or a disabled workflow.

## Common failures

### An `ingest_runs` row has `finished_at` NULL
The run was killed rather than finishing — the GitHub Actions job timeout, the
next cron lapping it, or the runner being reclaimed. Per-entry
transactions mean whatever it stored is intact and the next run picks up the
rest, so this is not data loss. It is a signal that the pass is too slow.
- Check `error` on that row: `run stopped at its deadline` means the run's own
  budget stopped it cleanly, which is working as designed. A NULL `finished_at`
  with no error means something external killed it, which is not.
- The usual cause is enrichment. `ingest_max_enrich_per_run` caps it and
  `ingest_run_deadline_seconds` bounds the whole pass; both must stay well
  under the `timeout-minutes` in `.github/workflows/ingest.yml`.

### The site loads but headlines are hours old
Ingestion has stopped. Check the most recent `ingest_runs` row.
- No recent row at all → check the schedule (above), then GitHub: check the
  workflow's run history; a repository with no activity for 60 days has its
  scheduled workflows disabled by GitHub.
- Recent row with a high `feeds_failed` → a publisher is blocking us, or DNS is
  failing. `select url, last_error, consecutive_failures from feeds where
  consecutive_failures > 0 order by consecutive_failures desc;`
- One bad feed is not an incident. Feeds back off exponentially to a six-hour
  ceiling and recover on their own.

### `/health/ready` returns 503 with `"database":"unreachable"`
Supabase has paused, or the credentials rotated.
- **Paused** is the common one on the free tier: seven days without database
  traffic pauses the project. Resume it in the Supabase dashboard, then check
  why the 15-minute ingestion cron — which exists partly to prevent this —
  stopped running.
- `"database":"timeout"` instead means it is reachable but slow. Look for a
  long-running query or an index that is not being used.

### The same story appears several times on the feed
Dedup is too loose for that case. Establish which layer *should* have caught it:
- Same story, different URLs, identical headline → layer 2. Check
  `dedup_simhash_max_distance`.
- Reworded headlines → layer 3. Check `dedup_embedding_min_cosine`, and check
  which embedder is live: `HashingEmbedder` is lexical and will not match a
  rewrite or a translation. Production must run `EMBEDDER=sentence-transformers`.

### Unrelated stories merged into one cluster
Worse than duplicates. Raise `dedup_embedding_min_cosine`, then look at the
offending pair — `select title, language from articles where story_cluster_id = N`.
Clusters are recomputed from the articles table, so correcting membership fixes
the counts.

### Database is over 70% of the free tier
The `ingest` workflow applies the retention window after every scheduled run,
and its last step prints the fraction. After an unusually large prune, run the
workflow with `reclaim`: a delete leaves the indexes at their old size, and
`reclaim` rebuilds them while the site stays up. Articles a reader has saved are never pruned. If the fraction is still high, shorten `article_retention_days`, then check for interaction rows
that should have been rolled up.

## How to restore a database backup
Supabase takes daily backups on the free tier and keeps them for seven days.
Restore from the dashboard into a **new** project, verify, then repoint
`DATABASE_URL`. Do not restore in place before you have looked at the data.

## How to roll back a deploy
Render keeps every deploy. In the service's Render dashboard, open the
Deploys tab and "Rollback" to the previous successful deploy (or redeploy an
older commit directly). Vercel works the same way from its Deployments tab —
"Promote to Production" on a prior deployment.
If the bad deploy included a migration, roll the migration back *first* —
`alembic downgrade -1` — or the old code meets a schema it does not understand.

## How to roll back a model version
Not applicable until Stage 6. When it is: model versions are registered and
promoted from the admin console, and article embeddings are unaffected because
the news encoder is frozen (ADR 0004, ADR 0005).

## Operating the private beta

### Making the first account an admin
No signup flow grants `admin` - it has to be set directly, once, before an
admin console session exists to do it any other way:
```sql
update user_profiles set role = 'admin' where id = '<supabase-auth-uuid>';
```
The row must already exist, which means that reader has signed in and hit any
authenticated endpoint at least once (profile creation is lazy - ADR 0007).
Every promotion after this first one goes through `/admin/users` and is
audit-logged; this one, by construction, cannot be.

### Inviting a beta reader
Only needed while `INVITE_ONLY=true` is set on the API; without it anyone who
signs in has full access (ADR 0021).

`/admin/invites` creates a code (`POST /v1/admin/invites`, `max_uses`,
optional `expires_at`). Send the code to the reader outside this system -
there is no invite-sending email flow yet, only redemption
(`POST /v1/invites/redeem`, or `/invite` in the web app). A reader who has
signed up but not redeemed sees `has_beta_access: false` on `/v1/me` and a
403 from `/v1/feed`, `/v1/saves`, `/v1/follows` and `/v1/history` - `/v1/me`
itself always stays reachable, since it is how they find out and fix it.

### A reader reports a problem you cannot reproduce
There is no session-replay yet (deferred - see Stage 4 status in README).
What you have: `/admin/audit-log` for anything an admin did, and direct SQL
against `interaction_events`/`impressions` filtered by `user_id` for what the
reader themselves did (position, surface, propensity, timestamp on every
row). Ask for their reader id from `/v1/me` rather than an email - this
system does not store one.

### Taking an article down
`/admin/articles`, or `POST /v1/admin/articles/{id}/takedown` with a reason.
This sets `removed_at`/`removed_reason` - the row survives (moderation
history, the audit log entry references it), but
`repositories.content._base_query()` is the one choke point every read path
shares, so it stops appearing anywhere on the site immediately. Restore from
`/admin/articles` or `POST /v1/admin/articles/{id}/restore`.

### An email says "comments are waiting for review" failed
Nothing is broken: failing is how it sends the email (ADR 0022). Open
`/admin/comments` and decide on each one. It comes at most once every ten
minutes, and each morning at 03:32 UTC while anything still waits.

No email although something waits: check the `comment-alert` job as in "The
schedule" above, then GitHub → Settings → Notifications → Actions, which has to
send failed workflows by email.

### A comment threatens someone's life or safety
Today, before anything else:

1. Copy its text, link, time and writer's id somewhere safe. The writer can erase
   the text at any moment, and then it is gone from here too.
2. Tell the police where the person in danger is, or your own if you cannot tell
   where that is. In India and the EU the emergency number is 112, in the UK 999.
3. Then remove it in `/admin/comments` with the reason "Against the law". If it is
   not listed there, report it yourself first, and it will be.
4. Give the writer's account details to the police only, and only when they ask
   in writing.
5. Write down what you did and when.

### A court or government office orders a comment removed
1. Check that it is real: find the office's address yourself and write to that,
   not to the one in the message.
2. Do it at once. India's limit is reported to be 3 hours from the order.
3. Remove only what the order names, with the reason "Against the law". Report it
   yourself first if the review page does not list it.
4. Keep the order and the time you acted. Ask a lawyer if it asks for a reader's
   details or for more than one comment.

### Someone complains about a comment
Complaints arrive at the address in `frontend/lib/contact.ts`, which the comment
rules and privacy pages show.

1. Answer within 24 hours to say it arrived.
2. Decide by the comment rules. Within 2 hours if it pretends to be someone or
   shares intimate images; otherwise within 7 days. (India's limits as reported
   by law firms, not checked by a lawyer.)
3. Say what you decided and why, and that they can answer if they disagree.
4. An objection to a removal is the same: look again, and approve the comment if
   the removal was wrong.
5. Keep the complaint and the answer, and no more about the person than that.

### A reader asks to be deleted
Point them at Settings → "Delete my account" (or `DELETE /v1/me` directly).
This removes their `user_profiles` row, cascading to saves and follows, and
sets `user_id` to `NULL` on their impressions and interaction events -
anonymised, not deleted, since those rows also represent aggregate product
measurement once identity is stripped. It does **not** delete their Supabase
auth account - no service-role key is wired up for that yet, so tell them
that step is separate and currently manual.

## Who to wake up
(you)
