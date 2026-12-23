# Comments and replies: plan

**Status:** approved 2026-12-22, with the recommended choice on all three
decisions. Steps 1 to 5 are built.

The goal is a comment section under each headline, with replies, as on
YouTube. The roadmap says "no comments", because of moderation across countries
and languages. Building this reverses that decision and needs an ADR. The plan
is shaped around that risk: moderation ships before posting does.

## What a reader sees

- A comment count on story and article pages, and the thread below the story.
- A comment button on every Discover card, with the count once there is one. A
  story with a single source opens at its publisher, so without the button its
  readers would never reach the comments.
- Anyone can read. Posting, replying, liking and reporting need sign-in.
- **Two levels, as on YouTube.** Replies sit under the comment that started the
  thread. Replying to a reply adds to the same thread and names the person.
- Sort by **Top** (default) or **Newest**.
- Writers can edit for 15 minutes (marked "edited") and delete at any time. A
  deleted comment with replies shows "Comment deleted", so the thread holds.
- Each comment shows its language. Comments in languages the reader did not
  choose are folded behind "Show 4 comments in Spanish": the same rule as
  articles, without hiding that a conversation exists.
- Plain text only, 2,000 characters. No images. Links are not clickable.

## Decisions for you

| | Recommended | Alternative |
|---|---|---|
| **1. Name shown** | A display name chosen before the first comment. Never the email | Name from the Google account: easier, exposes real names |
| **2. Who may post** | Any signed-in reader | Invited readers only: calmer, and nearly empty |
| **3. When a comment appears** | At once, except first comments and anything suspicious, which wait for you | Everything waits for you: safest, and slow |

## What a comment is attached to

The article, because stories are regrouped as new reports arrive and a comment
must not move or vanish with them. A story page shows the comments of all its
articles together.

Articles are deleted after 90 days, and their comments would go with them. As
with saved articles, one that has comments is kept.

## Data

- `comment_authors`: display name (3–30 characters, unique ignoring case and
  punctuation) and whether the person is blocked. Its own table because a
  profile can be read only by its owner, and a name has to be public.
- `comments`: article, author, thread (the top comment), replying-to, body,
  language, status (`visible`, `held`, `removed`, `deleted`), created and edited
  times. Likes and replies are counted when read, so the counts cannot drift.
- `comment_likes`: one per reader per comment.
- `comment_reports`: one per reader per comment, with a reason.

Row-level security on all four tables: everyone reads visible comments, and
writers and admins see the rest. Supabase's own public API cannot reach them.

## Endpoints

| Endpoint | Who | Cache |
|---|---|---|
| `GET /v1/articles/{id}/comments` | Anyone | 15 s shared, then up to 15 s stale |
| `GET /v1/articles/{id}/comments/mine` | Signed in: own comments and likes | None |
| `GET /v1/stories/{id}/comments` | Anyone: every report of the story together | 15 s shared, then up to 15 s stale |
| `GET /v1/stories/{id}/comments/mine` | Signed in: own comments and likes | None |
| `GET /v1/comments/{id}/replies` | Anyone | 15 s shared, then up to 15 s stale |
| `POST /v1/articles/{id}/comments` | Signed in | None |
| `PATCH` and `DELETE /v1/comments/{id}` | Its writer | None |
| `PUT` and `DELETE /v1/comments/{id}/like` | Signed in | None |
| `POST /v1/comments/{id}/report` | Signed in | None |
| `GET /v1/admin/comments`, `POST .../decision` | Admin, audit-logged | None |
| `GET /v1/admin/comment-authors/blocked`, `DELETE .../{id}/block` | Admin, unblocking audit-logged | None |

Every list uses cursor pagination. Top sorts by likes plus replies, newest
first among equals. It is a stated rule, not a model.

## Keeping it usable

- **Limits, checked in Postgres:** 1 comment every 15 seconds, 30 a day, and 5 a
  day for accounts under a day old. The existing Redis limiter lets requests
  through when Redis is down, which is right for reading and wrong for this.
- **Held for review:** every comment until
  one of the writer's has been approved, anything with a link, the same
  text twice, and words on a list kept for each language.
- **Three reports** from different readers hide a comment until it is reviewed.
- **One report** puts a comment in the admin queue while it still shows.
- **An alert:** an email within about twelve minutes of a comment being reported
  or held, and each morning while anything waits (`infra/supabase/schedule.sql`).
- **An admin queue:** approve, remove, or block the writer. A removal needs a
  reason, which the writer is told. Every decision is logged.
- **An off switch** through the existing feature flags: hide comments
  everywhere, or stop new ones, without a deploy.

An AI moderator is left out: it costs money per comment and is weakest in Hindi
slang and mixed Hindi-English, where help is needed most.

## Privacy and law

- Export includes a reader's comments, likes and reports.
- Deleting an account deletes the text of its comments, held and removed ones
  included. Threads keep an empty "Comment deleted". It also forgets a block:
  someone blocked can start over, but as a new writer whose comments all wait
  for review until one is approved.
- The privacy page is updated, and a short page of comment rules added, in all
  three languages.
- **To check before opening to the public:** the duties the EU Digital Services
  Act, India's IT Rules and the UK Online Safety Act put on sites that host
  comments, such as a contact for complaints and time limits for answering
  them. I can list what each asks for. Whether you meet it is a question for a
  lawyer.

## Order of work

Each step is one pull request that can go live alone, behind the switch.

1. ADR, tables, access rules, display names.
2. Reporting, the review queue, blocking, limits. Moderation first.
3. Posting, replying, editing, deleting, likes.
4. The comment section on story and article pages: phone, desktop, dark, three
   languages, keyboard and screen reader.
5. Two parts: export, deletion, the rules page and the privacy text; then a
   comment button with its count on every card.
6. Switch on for you alone, then for everyone.

## What it costs

- **Your time.** Someone has to look at the queue, ideally every day. If nobody
  will, comments should stay off.
- **Space.** Roughly 1 KB a comment, so 10,000 comments is about 10 MB of the
  500 MB.
- **A quiet start.** An empty comment section makes a site look empty. Cards
  show a count only once there is something to count.

## Left out for now

Notifications of replies, dislikes, pinned comments, images, following people,
and comments in the ranking model.
