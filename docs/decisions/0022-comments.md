# 0022. Comments and replies

**Date:** 2026-12-22
**Status:** Accepted. Reverses the roadmap's "no comments".

## Context

The roadmap left comments out because moderating them across countries and
languages costs more than a small site can pay. The owner wants a conversation
under each headline, as on YouTube, as the product's final form. The cost has
not gone away, so the design starts from it.

## Decision

Comments on articles, with one level of replies, as set out in
`docs/COMMENTS_PLAN.md`:

- **Moderation ships before posting:** reports, a review queue, blocking and
  limits come first.
- **Behind two switches:** one shows comments, one accepts new ones. Until the
  first is on, only admins see them.
- **One report is enough to be reviewed**, though it takes three to hide a
  comment. The owner gets an email within about twelve minutes, sent by GitHub
  because a workflow fails on purpose, so there is no email service to run.
- **A removal names the rule it broke**, one of those on the rules page, and its
  writer is told which and how to object.
- **A chosen display name, never the email or the account's name.** Names are
  unique ignoring case and punctuation, and names that sound like the site are
  refused.
- **Anyone signed in may post, and it appears at once**, except a person's first
  comment and anything suspicious, which wait for review. An admin's first does
  not wait: they are who would approve it.
- **Attached to the article.** Stories are regrouped as reports arrive, and a
  conversation must not move with them.
- **Opened where the reader is.** A card's comments open in a panel over the
  page; on an article or a story they arrive with it. The list is shared and
  cached for 15 seconds, and the reader's own part is asked for separately so
  the list never waits for it.
- **What a reader does shows at once** and is undone if the API refuses. A
  comment that fails to send stays, with its text, to be sent again.
- **Likes and replies are counted when read.** Row-level security lets people
  change only their own comments, so a stored count would need a way round it.

## Consequences

- Someone has to read the queue. If nobody does, the switch should be off.
- Four new tables hold text written by readers: the first personal content here.
  Export and account deletion cover it before posting opens.
- Counting on read is cheap at hundreds of comments per article. At thousands it
  would need stored counts.
- Laws on hosting comments (the EU Digital Services Act, India's IT Rules, the UK
  Online Safety Act) have to be checked before the switch is turned on for
  everyone.

## Alternatives rejected

- **A hosted comment service.** It costs money or shows adverts, and hands
  readers' identities to another company.
- **Automatic moderation by a language model.** A cost for every comment, and
  weakest in mixed Hindi and English.
- **Unlimited nesting.** Unreadable on a phone.
