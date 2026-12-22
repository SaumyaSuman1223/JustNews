# 0019. Shared stories are stored first

**Date:** 2026-12-22
**Status:** Accepted

## Context

The database holds ninety days of about 800 articles a day, and the feeds
publish more than that, so every run chooses. It took the newest entry from
each feed in turn. That gave every publisher a place, and almost no story two:
the newest thing each outlet has published is rarely the same thing. After the
first full run the live site had six stories reported by more than one outlet,
and the briefing (ADR 0018), "Across languages" and story pages all depend on
those.

## Decision

Before choosing, a run embeds the last 36 hours of what the feeds are offering
and finds the entries another outlet is also reporting, by the same test that
groups articles once stored. Up to half the run's allowance goes to those, the
most widely reported first. The rest is dealt round the feeds as before.

- Entries already stored are compared too, so a follow-up from a second outlet
  counts as shared hours after the first was stored.
- Nothing is compared when the allowance covers everything on offer.

Measured on all 63 configured feeds on 2026-12-22 (1,961 distinct entries),
storing 200 into an empty database:

| | Told by 2+ outlets | By 3+ | Across languages |
|---|---|---|---|
| Newest from each feed | 1 | 0 | 0 |
| Shared stories first | 24 | 6 | 6 |

## Consequences

- Each run embeds about 1,100 more short texts on the runner: 25 seconds on a
  development machine, longer on GitHub's. `ingest_intake` logs the time.
- What the site holds leans towards what several newsrooms chose to report. The
  half that is dealt round the feeds is what keeps a story only one outlet has.
- A feed that answers "not modified" offers nothing to compare in that run, so
  its stored reports do not make another outlet's shared.

## Alternatives rejected

- **Storing everything.** The feeds offered 890 articles from the last day,
  with the busiest cut off at 60 entries. That is already more than the free tier's 500 MB can hold for ninety days.
- **Comparing with stored articles in the database.** A vector search for each
  of a thousand entries, across an ocean, for what the feeds already show.
