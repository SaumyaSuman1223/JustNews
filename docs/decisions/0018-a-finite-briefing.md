# 0018. The front page opens with a finite briefing

**Date:** 2026-12-22
**Status:** Accepted

## Context

For You opened on a ranked list like any other reader's. What this product can
do that others do not - recognise one event across languages - was a line of
small print on some cards and a module in the rail.

Readers are pulling away from the endless list. In the Reuters Institute's
[Digital News Report 2026](https://reutersinstitute.politics.ox.ac.uk/digital-news-report/2026/dnr-executive-summary),
42% sometimes or often avoid the news, 45% prefer news that does not take
sides, and people who use AI for news value seeing several outlets on one
story and reporting translated from other languages.

## Decision

For You opens with **the briefing**: five stories, each in the reader's
language beside how other outlets headlined the same event. It ends, and says
it has. The ranked feed follows for whoever wants more, without repeating the
briefing's stories.

- **Which stories** is a stated rule, not a model: outlets reporting it and
  languages it is in, on a log scale, halved every twelve hours. A second
  headline in the reader's languages helps, because the comparison is the point,
  but it does not outrank a much bigger story. (Choosing comparable stories
  strictly first was tried on production articles: a comedian at a press dinner
  displaced a sunk warship.) It is the same for everyone who reads the same
  languages.
- **Only the reader's languages are quoted.** Others are counted.
- **A story needs something to compare, or three outlets.** Added the day this
  went live: the first live briefing led with a sponsorship deal one English and
  one Danish outlet had reported, with nothing beside it.
- **Wire copy counts once.** Identical headlines are one headline.
- **Fewer than three stories is not a briefing**: the page opens on the feed.
- **Headlines link to the outlet that wrote them.** The story's own headline
  links to its page on JustNews.
- **It asks first.** A comparison across languages needs to know the reader's
  languages, so a first visit is asked, starting from the page's language and
  the browser's. The topics question waits until this one is answered.

## Consequences

- Nothing in the briefing is logged as an impression. It has no propensity to
  record, since nothing is sampled, and logging it would mix an editorial list
  into the ranker's training data (ADR 0015). The cost is that we cannot yet
  measure how much it is read.
- A story in both the briefing and the ranked page is served by the ranker but
  not drawn. It has an impression and no view, which ADR 0015 already treats as
  not seen.
- It is only as good as the grouping. Two events joined by mistake would be
  shown side by side at the top of the page, so the same-event threshold matters
  more than it did.
- A language with few outlets gets no briefing until more of its feeds arrive.
  Which stories ingestion keeps matters as much as how many (ADR 0019).

## Alternatives rejected

- **A generated summary of each story.** It would put our words where the
  publishers' are, cost money on a free tier, and be the thing readers trust
  least. The outlets' own headlines already show the difference.
- **Translating headlines into the reader's language.** The same cost, and it
  loses the wording, which is what differs.
- **A separate Briefing page.** Another destination (ADR 0011 keeps three), and
  the people it is for are the ones who will not go looking.
