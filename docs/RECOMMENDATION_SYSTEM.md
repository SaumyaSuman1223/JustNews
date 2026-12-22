# How JustNews finds, ranks and recommends news

**As of 2026-10-11.** This describes the system as it runs in production today, read from the code and checked against the live site. Where something is built but not switched on, or switched on but starved of data, it says so.

The decisions behind it are in ADRs 0004, 0005, 0006, 0012, 0013, 0014, 0015 and 0016. The file map at the end says where each piece lives.

## 1. The short version

JustNews does three separate jobs, and it helps to keep them apart:

1. **Retrieval into the corpus.** A scheduled job reads publishers' feeds, drops duplicates, turns each headline into a vector, tags it with topics, and groups reports of the same event into one *story*, across languages. Nothing here is per reader.
2. **Ranking a page.** When a reader opens Discover, the API pulls a pool of recent candidates, gives each one a score, keeps one article per story, and arranges the page so it isn't all one publisher, one language or one subject.
3. **Learning from what happens.** With the reader's consent, the site records which cards it served, which were actually seen, and which were opened. That feeds back into ranking, and it is the data a learned model will train on.

Three rules shape all of it:

- **No model runs during a request.** Every vector is computed when an article is ingested. Ranking is arithmetic on stored numbers (ADR 0004).
- **A reader only ever sees languages they asked for.** Every candidate query filters on language first.
- **Nothing about a reader is recorded without consent.** No consent means no impression rows, no click rows and no device history.

**The live corpus right now:** 46,830 articles from 391 sources in 32 languages, grouped into 1,590 multi-report stories, tagged against 17 top-level topics.

## 2. Building the corpus

This is `justnews-ingest run`, scheduled every 15 minutes on GitHub Actions. In practice GitHub runs it every 3 to 7 hours (see §11).

### 2.1 Where articles come from

| Source | Role | Limits |
|---|---|---|
| RSS and Atom feeds | The primary source. The seed file sets up 63 feeds in English, Spanish and Hindi | Polled with conditional requests, so an unchanged feed costs nothing. A failing feed backs off on its own |
| GNews API | Backfill only, for languages and topics where the feeds are thin. It creates a source for every publisher it returns | 100 calls a day on the free tier, 1 call per run, and results arrive 12 hours late |
| The article's own page | Metadata only: the publisher's canonical link, share image and author, read from the page's `<head>` | Best effort. A failure never drops the article |

Production holds more than the seed file describes: 391 sources in 32 languages. Part of that is GNews backfill. Part is feeds in other languages (Le Monde, tagesschau and BBC Arabic among them) that are in the production catalogue but not in the current seed file. Those extra languages are why a story can show "reported in 4 languages" to a reader who only reads one.

**What is stored per article:** title, a snippet of at most 300 characters, image link, source, author, language, publish time and the canonical link. Never the article's text. Articles older than 90 days are deleted.

### 2.2 The steps for each new entry

1. **Known-link screen.** Entries whose canonical link is already stored are dropped before anything expensive happens. In a steady state that is nearly all of them.
2. **Fingerprint.** A 64-bit SimHash of the title.
3. **Vector.** The title (counted twice) and the snippet are encoded into 384 numbers by a frozen multilingual sentence encoder, `paraphrase-multilingual-MiniLM-L12-v2`. "Frozen" means it is never retrained, so no article ever needs re-encoding. Because the encoder puts 50+ languages in one shared space, the same event reported in English and Hindi lands close together.
4. **Duplicate and story check** (§2.3).
5. **Topics** (§2.4).
6. **Search index.** Title and snippet are indexed for full-text search in the article's own language.

### 2.3 Duplicates and stories

Each new article is compared with everything published in the 72 hours around it, cheapest test first:

| Layer | Test | Result |
|---|---|---|
| 1 | Same canonical link | Dropped as a duplicate |
| 2 | Title fingerprints differ by 3 bits or fewer of 64 | Joins that article's story (syndicated wire copy) |
| 3 | Vector cosine of 0.80 or more with the nearest article | Joins that article's story (independent reports, in any language) |

A *story* (`story_clusters`) is only created when a second article joins a first. Each story keeps a running count of its articles, distinct sources, languages and countries. Those counts are what ranking later reads as "how widely is this being reported".

The 72-hour window stops an anniversary piece merging with the original event.

### 2.4 Topics

Topics are IPTC Media Topic concept ids, never free-text labels (ADR 0006). Each article gets up to three, tried in this order:

| Method | Confidence stored | When |
|---|---|---|
| The publisher's own category, mapped to IPTC | 0.95 for the first, 0.70 for others | The publisher labelled it and the label is in the mapping table |
| The feed's section ("this is the Sport feed") | 0.80 | The feed is topical |
| Keyword match on title and snippet | 0.45 for the first, 0.30 for others | Everything else. Small word lists in English, Spanish and Hindi |

A wrong topic is treated as worse than none, so the keyword lists are deliberately small. At the last count about 16% of articles had no topic.

## 3. What the site knows about a reader

What ranking can use depends on who is reading.

| Signal | Signed out, no consent | Signed out, consented | Signed in | Signed in and invited |
|---|---|---|---|---|
| Reading languages ("Read in") | cookie | cookie | account | account |
| Topic picks ("Make it yours") | cookie | cookie | cookie | become topic follows |
| Recently opened articles | — | last 30, kept on the device | account history | account history |
| Saves and shares | — | — | — | yes |
| "Not interested" | — | — | — | yes |
| Followed topics, sources and stories | — | — | — | yes |
| Cards shown but not opened | — | this browsing session | account | account |
| Is the page logged? | no | yes | only with consent | only with consent |

**How each is kept:**

- **Languages** (`jn_read`) and **topic picks** (`jn_interests`, up to 12) are the reader's own stated preferences, so they need no consent, the same footing as the dark-mode setting.
- **Device history** (`jn_reads`) is observed reading, so it exists only with analytics consent. It holds up to 30 article ids and nothing else. The server reads it per request and stores nothing from it. Withdrawing consent deletes it.
- **The browsing session id** (`jn_sid`) is only issued after consent.

## 4. Ranking a Discover page

Discover has three views: **For You**, **Top** and any **topic**. All three are one endpoint, `GET /v1/discover`, and one ranker, called ranker v2 (`heuristic_v2`).

### 4.1 Who gets which ranker

| Reader | For You | Top and topics |
|---|---|---|
| Signed out | Ranker v2, personalised from topic picks and, with consent, device history | Ranker v2 |
| Signed in, not invited | Ranker v2, from the account | Ranker v2 |
| Signed in and invited | **The experiment:** 90% get ranker v2, 10% get a plain newest-first feed | Ranker v2 |

The 10% newest-first group is the *holdout*: the baseline ranker v2 has to beat. A reader's group is fixed by a hash of their account id, so they stay in it. An admin switch (`heuristic_ranker`) can send the whole experiment to newest-first at once. It does not affect the other cells of this table.

### 4.2 Step 1: the reader, frozen at one moment

Everything about the reader is read "as of" the instant the first page was ranked. That instant travels in the page cursor, so scrolling to page 2 recomputes the *same* ranking instead of a new one (§4.7).

From the reader's history the ranker builds:

- **A profile vector.** The weighted average of the vectors of what they opened, saved and shared, pushed away from what they marked "not interested", scaled to unit length. It needs at least 2 reads to exist.
  - Signed in: an open counts 1.0, a share 2.0, a save 2.0. Each halves in weight every 7 days. Up to 100 are used.
  - Signed out: the device's list, newest first, each one counting 0.9 times the one before.
  - The last 20 "not interested" articles are subtracted at half weight.
- **Topic and source lifts.** How much more of a topic or source the reader reads than a typical reader would, on a log scale. One click moves it a little; twenty move it a lot. Clipped so no single topic can swamp everything else.
- **Follows.** Topics, sources and stories. Signed-out topic picks count as followed topics.
- **Seen.** Articles opened in the last 14 days.
- **Fatigue.** How many times each article was shown in the last 72 hours and not opened. "Shown" means the card was recorded on screen, or sat in the first six positions.

A reader the site knows nothing about has none of these. Every personal term is then zero and the page is the non-personal order.

### 4.3 Step 2: candidates

The pool is chosen by **time, never by a fixed count**. An earlier version took "the newest 200" and ended up with 64 briefs from one busy publisher and nothing from slower desks.

| Pool | What | Limits | Used by |
|---|---|---|---|
| Time window | Everything published in the window, in the reader's languages | At most 40 per source, 1,200 in total. Window: 36 hours for For You and Top, 7 days for a topic | All views |
| Nearest to profile | The articles closest to the reader's profile vector | 150, from the last 72 hours | For You, when a profile exists |
| Followed stories | New reports on stories the reader follows | 60, from the last 72 hours | For You and topics |

The pools are merged, duplicates removed, and anything marked "not interested" dropped. At this stage only light rows are fetched: ids, source, story counts and the cosine to the profile, computed inside Postgres. Titles and pictures are fetched later for just the cards served.

### 4.4 Step 3: the score

Each candidate gets one score. Every term **adds to a log score**, which means each one multiplies the article's relevance. That keeps terms readable: "followed source, ×1.4" is true whatever else is going on.

| Term | What it measures | For You | Top | Topic |
|---|---|---|---|---|
| Recency | Halves every N hours | 18 h | 12 h | 36 h |
| Importance | How widely the story is carried: more for each doubling of outlets, more for each extra language | ×1.0 | ×1.5 | ×1.0 |
| Source trust | A per-source score from 0 to 1. A low score halves at worst, never zeroes | yes | yes | yes |
| Language order | First reading language ×1.0, second ×0.85, third ×0.70 | yes | yes | yes |
| Similarity to profile | Cosine between the article and the reader's profile | 3.0 | off | 1.0 |
| Topic lift | Reader's affinity for the article's best-matching topic | 0.6 | off | off |
| Source lift | Reader's affinity for the source | 0.3 | off | 0.2 |
| Followed topic | | ×2.0 | off | off |
| Followed source | | ×1.4 | off | ×1.4 |
| Followed story | | ×2.0 | off | ×2.0 |
| Fatigue | Shrinks with each time shown and not opened | 0.6 | 0.3 | 0.5 |
| Already opened | | ×0.15 | ×0.30 | ×0.20 |
| Popularity | Opens per time seen, across all readers, over 7 days | 0.3 | 0.3 | 0.3 |

Two things worth knowing about popularity:

- It is **opens divided by times seen**, not raw opens. A card everyone is shown first is not popular just because some of them opened it.
- It is measured against a 5% baseline and smoothed, so an article needs real evidence before it moves.

So the three views differ only in weights. **Top** is importance-led and ignores the reader's reading. **For You** is reading-led. **A topic** looks back a week and mostly orders by time and similarity.

### 4.5 Step 4: one article per story

If several candidates belong to the same story, only the best-scored one stays. For a bilingual reader, the language term decides which report of a story they see: their first language wins unless the other report is clearly stronger.

The 300 best-scored survivors go on to the next step. The feed ends after them.

### 4.6 Step 5: arranging the page

A pure score order would put ten versions of the day's biggest subject first. So the page is built one position at a time. At each position the ranker picks the candidate with the best balance of **score** against **redundancy** with what is already on the page. This is called MMR (maximal marginal relevance).

- **Redundancy** is the highest similarity to any card already placed. Two cards from the same publisher count as 0.3 similar even when they cover different events.
- **Balance:** 70% score to 30% redundancy for For You and topics; 60/40 for Top, which should be more varied.

On top of that, hard rules:

| Rule | Limit |
|---|---|
| Per source | At most 5 cards in any 24 in a row, and never three in a row |
| Per language | For a reader of two languages, no language takes more than 70% of any 24 in a row. For three or more, 60% |
| Exploration (For You only) | One slot in every 12 goes to a story outside what the reader reads |

The rules relax, language first and then source, only when nothing else is left to place.

**Why the language rule exists.** With only a score penalty on the second language, an English-and-Hindi reader's Top page came out 47 English to 3 Hindi. A guaranteed share is what makes a chosen language actually appear.

**Exploration.** The slot is drawn at random from the pool's 150 most important stories whose topics the reader neither follows nor reads. It is spread through the feed, not parked at the end, and the card says so: "Something different, on purpose".

**Sampling, and why.** When a page is being logged, the order is not the single best arrangement. At each position the ranker picks randomly among the top 20 options, weighted heavily toward the best, with a 5% share spread evenly so each of them keeps a real chance. It then records the **probability that card had of landing there**, called its *propensity*.

That number is what makes later evaluation honest. To ask "would a different ranker have done better?" from logs, you need to know how likely each logged choice was. It cannot be reconstructed afterwards, which is why it has been written from the first logged page.

When a page is not logged (no consent), there is nothing to learn from randomness, so the order is the plain best choice at each step. That page is the same for every such reader, which is what allows it to be cached.

### 4.7 Scrolling: the cursor

Pages are never fetched by offset into a moving list. The cursor carries:

- the moment the feed was ranked;
- how many cards have been served;
- the random seed;
- for a signed-out reader, the device history it was personalised from.

Page 2 recomputes the identical ranking and takes the next slice. So no story repeats at the join and none is skipped, with no state kept on the server. A new article published while the reader scrolls does not shuffle the rows under them.

One exception: an article marked "not interested" since the feed was ranked is removed from later pages, without disturbing anyone else's position.

### 4.8 Why a card is there

Every For You card can carry one reason: the single term that actually moved it. They are checked in this order, most personal first:

1. An exploration slot: "Something different, on purpose"
2. A followed story: "New on a story you follow"
3. A followed topic: "Because you follow Politics"
4. A followed source: "From a source you follow"
5. Similarity of 0.35 or more to the profile: "Like stories you've read"
6. Three or more recent opens: "Trending now"

A card placed on recency and importance alone shows no reason. The site doesn't invent one.

### 4.9 How the web page lays it out

The API returns an order; the page draws it as a lead story, then rows of three, then a wide feature, repeating. A story with no picture never takes a picture-led slot when one with a picture is nearby, so a card can be drawn a few places from where it was served. Both positions are recorded (§5).

### 4.10 Caching

The first page for a signed-out reader with no consent, no device history and no topic picks is identical for everyone asking for the same view, languages and page size. It is kept for 60 seconds, and served up to 5 minutes stale while it refreshes in the background.

Anything personal, and anything logged, is never cached. A cached personal page would replay placements, and their probabilities, that no ranker decided for that request.

## 5. Logging, and what is measured

### 5.1 What is recorded

| Record | When | Holds |
|---|---|---|
| **Impression** | A card is served on a logged page | Reader or session, article, position in the whole feed, surface, interface language, ranker name, propensity, time |
| **View** | The card was at least half visible for one second | The impression, where it was actually drawn, and in what shape (lead, wide, card, row, page) |
| **Event** | The reader did something | Open, share, "not interested" and its undo. Linked to the impression that produced it |
| **Save, follow** | Declared by the reader | Kept as state, not as events |

The **surfaces** are: feed (For You), top, topic, search, explore, onboarding and aquila.

### 5.2 Rules that protect the data

- **Consent gates everything.** No consent header, no rows.
- **A signed-out open counts only against an impression that same browsing session was served.** Without that, anyone could post opens to push an article up "Most read".
- **A view is only accepted for the reporter's own impressions.**
- **Views are batched** by the browser, up to 100 per report.

### 5.3 What is measured

- **The experiment.** The admin console reports click-through by ranker name, which is the ranker v2 versus newest-first result, and click-through by surface.
- **Seen, not just served.** Because views are recorded, a card below the fold that nobody scrolled to is not counted as ignored.

### 5.4 What flows back into ranking

| Logged | Becomes |
|---|---|
| Opens, shares, saves | The profile vector, and topic and source lifts |
| Views without an open | Fatigue |
| Opens | "Already opened" |
| Views and opens across all readers | Popularity, the "Trending" reason, and the Most read list |

## 6. The other places the site chooses what to show

Not everything is ranker v2. This is every surface and how it picks.

| Surface | How it chooses | Personal? |
|---|---|---|
| **Discover: For You, Top, topics** | Ranker v2 (§4) | Yes, for For You |
| **Rail: Across languages** | Stories from the last 48 hours reported in the reader's languages *and* at least one other, widest coverage first. Shows the reader's-language headline and counts outlets per language | By language only |
| **Rail: Most read** | The most-opened articles in the last 24 hours. An article nobody opened never appears | No |
| **Rail: Today's Aquila** | The latest edition's front page | No |
| **Story page** | Every report in the story, grouped by language, its Perspectives, and other stories from its topic | No |
| **Article page** | The article, its story's other reports, and more from its topic | No |
| **Source and edition pages** | Newest first | No |
| **Search** | Full-text match, newest first (§6.1) | No |
| **Onboarding deck** | A stratified sample across topics (§6.2) | It learns from it |
| **Aquila Tribune** | An edition composed ahead of time and frozen (§6.3) | No |
| **Perspectives** | A story's or topic's articles grouped by the publisher's role (§6.4) | No |
| **Saved, History, Following** | The reader's own lists, newest first | Their own data |

### 6.1 Search

- **Matching** is Postgres full-text search over title and snippet. It understands quoted phrases, `or` and a leading minus.
- **Language handling:** searching in exactly one language uses that language's word stemming. Searching across several uses literal word matching, which works in any script but won't match "running" to "run".
- **Order** is newest first, not best-match first. That keeps paging simple, and news search skews toward "what just happened".
- **Filters:** topic, source, language, and a date range of day, week or month.
- **Grouped results:** the first page also lists up to 5 topics and 5 sources whose *names* match, and the total count.

Search is lexical. It does not use the vectors, so a query in English will not find a Hindi article about the same thing.

### 6.2 The onboarding deck

For a reader with no history, the deck is how the site finds out what they like without asking them to tick boxes.

- 20 cards, at most 3 per top-level topic, drawn from the 30 best recent candidates in each topic.
- Within a topic, cards are weighted by popularity, source trust and language match. Follows and "already seen" are deliberately ignored: boosting what the reader already follows would bias the very thing the deck exists to measure.
- Positions are randomised and each card's draw probability is logged.
- Engaging with 2 different articles in one topic follows that topic automatically.

### 6.3 The Aquila Tribune

Aquila is a publication, not a feed. Three times a day a job composes one edition per language and freezes it. Serving an edition involves no ranking at all (ADR 0012).

- **Window:** everything since the previous edition, so the midday paper is what changed since morning. On a thin day it widens to 48 hours. Fewer than 8 usable articles and no edition is published.
- **Selection:** one article per story and at most 2 per source per page. Candidates are ordered by recency, weighted by source trust and by how widely the story is carried, so a story three languages are reporting can lead over a newer brief.
- **Shape:** a front page (1 lead, 6 secondaries, 1 in-focus piece, 3 briefs) and up to 8 section pages, each needing at least 3 articles.
- Every reader of a language gets the same paper, so every slot's propensity is 1.

### 6.4 Perspectives

A perspective is a fact about **who published**, never a guess about what an article thinks (ADR 0013). Each source can carry a role: industry, government, academic, investor, consumer or public. A story's Perspectives are its articles grouped by that role. Wire services and sources with no role are left out. In practice few sources have a role yet, so Perspectives rarely appear.

## 7. FINDING, the learned model

The roadmap's ranker is derived from FINDING (Yu et al., CIKM '23). It is **built end to end and not serving anyone**.

### 7.1 What it would change

Ranker v2 summarises a reader as one average vector. FINDING replaces that with a small trained model, a *user tower*, that reads the reader's last 50 articles in order and produces a better vector. Everything else in §4 stays the same: the `finding_v1` policy is ranker v2 with that vector swapped in as the profile.

### 7.2 How it serves without running a model per request

1. The tower is trained offline (`ml/finding/jnfinding`) over the frozen article vectors.
2. It is exported to ONNX files.
3. A scheduled job, `justnews-ingest user-vectors`, runs those files for every reader with at least 5 positive reads in the last 30 days, and stores one vector per reader.
4. At request time the ranker reads that stored vector. Ranking is still a dot product.

A reader with no stored vector is ranked by ranker v2's own profile.

### 7.3 What "FINDING" means here

Training follows FINDING's procedure: readers are clustered into groups, each group has its own model, group models are blended with a global model layer by layer, and readers are re-clustered as training goes. It runs over **simulated** clients replayed from logs. **Serving is centralised.** This is not a federated production system and is not described as one.

### 7.4 Results so far

On the public Adressa news dataset (`ml/finding/RESULTS.md`):

- The paper's own code reproduces the paper's ranking metrics to within about a point.
- Our tower reproduces the paper's main claim: FINDING training matches ordinary centralised training (74.1 ± 0.9 against 73.6 ± 0.8 AUC over three runs). The difference is inside run-to-run noise.

### 7.5 Why it isn't live

- **The gate.** `finding_v1` joins the experiment only after an offline replay (`jnfinding.replay`) shows it ordering JustNews's own logged pages better than the ranker that served them.
- **Data.** That needs real reading logs, and FINDING's groups need hundreds of active readers to mean anything.
- **Licence.** The public datasets are research-licensed, so weights trained on them are never deployed.

## 8. Built, but not used by the website

| Piece | Status |
|---|---|
| Ranker v1 (`heuristic_v1`) | Still registered so that rolling back is a one-line change. Serves nobody |
| `GET /v1/feed` | The experiment's own endpoint. The website reaches the same code through `/v1/discover` |
| `GET /v1/explore` | A non-personal ranked page. The website no longer calls it |
| `GET /v1/blindspots` | Stories with no coverage in the reader's languages. No page shows it |
| `GET /v1/articles/top` | An earlier importance order. Replaced by Discover's Top view |
| `finding_v1` | Registered, outside the experiment (§7) |

## 9. What is weak today

These are the real limits, in rough order of how much they affect a reader.

1. **Almost no behaviour data yet.** Popularity, fatigue, "Trending", Most read and the experiment itself all depend on consented readers. Until the beta opens, Discover is mostly recency, importance and trust.
2. **Stale content.** GitHub runs the 15-minute ingest every 3 to 7 hours. The recency term is working on news that can be several hours old, and Aquila's editions publish late.
3. **Hindi is thin.** A live check found 45 stories on the Hindi Top page and none of them multi-source, against 9 of 50 for English. The cross-language grouping depends on enough outlets per language.
4. **One vector per reader.** An average of everything someone reads cannot hold two unrelated interests well. A cricket-and-markets reader's profile points between the two. This is the main thing FINDING's tower is meant to fix.
5. **Topics are coarse.** About 16% of articles have none, and the fallback classifier is a short keyword list. Topic lifts and the exploration rule both lean on topics.
6. **Search is lexical and time-ordered.** It cannot find a story across languages, and the best match is not first.
7. **Source trust is a hand-set number per source**, defaulting to 0.5. Nothing learns it.
8. **Perspectives are mostly empty**, because few sources have a role assigned.
9. **No rate limiting in production.** Unrelated to ranking quality, but it means the opens that drive "Most read" are protected only by the session rule in §5.2.

## 10. Where each piece lives

| Piece | File |
|---|---|
| Ingest run, storing an entry | `apps/ingestion/src/justnews_ingestion/pipeline.py` |
| Duplicates and stories | `apps/ingestion/src/justnews_ingestion/dedup.py` |
| Topics | `apps/ingestion/src/justnews_ingestion/classify.py` |
| The encoder | `packages/core/src/justnews_core/embedding.py` |
| Aquila's composer | `apps/ingestion/src/justnews_ingestion/aquila.py` |
| Scoring and arranging (pure arithmetic) | `backend/src/justnews_api/services/scoring.py` |
| Ranker v2's pipeline | `backend/src/justnews_api/services/recommend.py` |
| Candidate and signal queries | `backend/src/justnews_api/repositories/recommend.py` |
| Discover's views and logging | `backend/src/justnews_api/services/discover.py` |
| The experiment and its policies | `backend/src/justnews_api/services/feed.py` |
| Cursors | `backend/src/justnews_api/services/cursor.py` |
| Opens, views, events | `backend/src/justnews_api/services/interactions.py` |
| Search | `backend/src/justnews_api/services/search.py` |
| Onboarding deck | `backend/src/justnews_api/services/exploration_deck.py` |
| The read cache | `backend/src/justnews_api/core/cache.py` |
| Browser: view and open reporting | `frontend/lib/track.ts` |
| Browser: device history, topic picks | `frontend/lib/readHistory.ts`, `frontend/lib/interests.ts` |
| Reader-vector job | `apps/ingestion/src/justnews_ingestion/user_vectors.py` |
| FINDING training, export, replay | `ml/finding/jnfinding/` |

## 11. One operational note

The schedules in the workflow files are not what happens. GitHub's free scheduler runs this repository's 15-minute ingest and 10-minute uptime jobs every 3 to 7 hours, and Aquila's three editions several hours late. Every time figure in this report that depends on ingest ("36-hour window", "since the previous edition") is correct in the code and looser in practice until something else triggers those jobs.
