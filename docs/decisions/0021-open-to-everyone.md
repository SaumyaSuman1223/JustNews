# 0021. Signing in is enough

**Date:** 2026-12-22
**Status:** Accepted. Turns off the gate of ADR 0008.

## Context

The feed, saves, follows and history needed an invite code as well as an
account. That suited a private beta. The aim now is more readers, and a new one
who signed in to save a story was asked for a code they had no way to get.

## Decision

Anyone who signs in has full access. The gate stays in the code behind one
setting, `INVITE_ONLY`, off by default, so a bad day can be answered without a
release. Admin access is unchanged.

## Consequences

- Every signed-in reader's For You now goes through the ranking experiment,
  which was limited to invited readers. That is more data, and it means some new
  readers get the control ranking.
- Retention cohorts start at the invite for those who had one and at first
  sign-in for everyone else.
- Accounts are free to make, so abuse has to be handled where it can happen:
  comments carry their own limits and blocking.
