"""Comments end to end: posting, replying, editing, deleting, liking, reading."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient, Response
from justnews_testing.auth import make_access_token
from justnews_testing.beta import make_beta_headers
from justnews_testing.factories import make_article, make_source
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from justnews_api.services.comments import clean_body
from justnews_core.errors import ValidationError
from justnews_core.models import (
    Article,
    Comment,
    CommentAuthor,
    FeatureFlag,
    StoryCluster,
    UserProfile,
)


@pytest.fixture
async def article_id(session: AsyncSession) -> int:
    session.add_all(
        FeatureFlag(key=key, enabled=True, description=key)
        for key in ("comments", "comments_posting")
    )
    article = await make_article(session, await make_source(session))
    await session.commit()
    return article.id


def _headers(user_id: UUID) -> dict[str, str]:
    return {"authorization": f"Bearer {make_access_token(user_id=str(user_id))}"}


async def _add(session: AsyncSession, article_id: int, writer: UUID | None, **values: Any) -> int:
    comment = Comment(
        **{
            "article_id": article_id,
            "author_id": writer,
            "body": "Hello",
            "language": "en",
            "status": "visible",
            "created_at": datetime.now(UTC) - timedelta(hours=1),
            **values,
        }
    )
    session.add(comment)
    await session.commit()
    return comment.id


async def _writer(session: AsyncSession, name: str = "Ana") -> UUID:
    """Someone a month old, with a name and no comments."""
    writer = uuid4()
    session.add(UserProfile(id=writer, created_at=datetime.now(UTC) - timedelta(days=30)))
    await session.flush()
    session.add(CommentAuthor(user_id=writer, display_name=name, name_key=str(writer)))
    await session.commit()
    return writer


async def _trusted(session: AsyncSession, name: str = "Ana") -> UUID:
    """A writer with an approved comment elsewhere, so new ones show at once."""
    writer = await _writer(session, name)
    other = await make_article(session, await make_source(session, slug=f"source-{uuid4()}"))
    await _add(session, other.id, writer, body="Approved before")
    return writer


async def _post(
    client: AsyncClient, article_id: int, writer: UUID, body: str = "A fair point", **more: Any
) -> Response:
    return await client.post(
        f"/v1/articles/{article_id}/comments",
        json={"body": body, "language": "en", **more},
        headers=_headers(writer),
    )


async def _read(client: AsyncClient, path: str, **params: Any) -> dict[str, Any]:
    response = await client.get(path, params={"languages": "en", **params})
    assert response.status_code == 200, response.text
    page: dict[str, Any] = response.json()
    return page


class TestPosting:
    async def test_shows_at_once_for_a_known_writer(
        self, client: AsyncClient, session: AsyncSession, article_id: int
    ) -> None:
        posted = await _post(client, article_id, await _trusted(session))
        assert posted.status_code == 201
        assert posted.json()["status"] == "visible"
        [shown] = (await _read(client, f"/v1/articles/{article_id}/comments"))["items"]
        assert (shown["body"], shown["author_name"]) == ("A fair point", "Ana")
        assert "status" not in shown and "author_id" not in shown

    async def test_a_first_comment_is_seen_by_its_writer_only(
        self, client: AsyncClient, session: AsyncSession, article_id: int
    ) -> None:
        writer = await _writer(session)
        assert (await _post(client, article_id, writer)).json()["status"] == "held"
        path = f"/v1/articles/{article_id}/comments"
        assert (await _read(client, path))["items"] == []
        # The list is cached for everyone, so an admin reading it sees no more.
        admin = await make_beta_headers(session, role="admin")
        seen = await client.get(path, params={"languages": "en"}, headers=admin)
        assert seen.json()["items"] == []
        mine = await client.get(f"{path}/mine", headers=_headers(writer))
        assert [c["status"] for c in mine.json()["comments"]] == ["held"]
        others = await client.get(f"{path}/mine", headers=_headers(uuid4()))
        assert others.json() == {
            "comments": [],
            "liked_ids": [],
            "author": {"display_name": None, "blocked": False},
        }
        assert mine.json()["author"]["display_name"]

    async def test_refusals(
        self, client: AsyncClient, session: AsyncSession, article_id: int
    ) -> None:
        writer = await _trusted(session)
        assert (await _post(client, article_id, writer, "  \n ")).status_code == 422
        assert (await _post(client, article_id, writer, "x" * 2001)).status_code == 422
        assert (await _post(client, article_id, writer, language="??")).status_code == 422
        assert (await _post(client, 999_999, writer)).status_code == 404
        assert (await _post(client, article_id, uuid4())).status_code == 409
        anonymous = await client.post(
            f"/v1/articles/{article_id}/comments", json={"body": "Hi", "language": "en"}
        )
        assert anonymous.status_code == 401
        assert (await _post(client, article_id, writer)).status_code == 201
        again = await _post(client, article_id, writer, "Again")
        assert again.status_code == 429
        assert again.json()["error"]["details"] == {"limit": "interval"}

    async def test_the_switches(
        self, client: AsyncClient, session: AsyncSession, article_id: int
    ) -> None:
        writer = await _trusted(session)
        path = f"/v1/articles/{article_id}/comments"

        async def switch(key: str, enabled: bool) -> None:
            await session.execute(
                update(FeatureFlag).where(FeatureFlag.key == key).values(enabled=enabled)
            )
            await session.commit()

        await switch("comments_posting", False)
        assert (await _post(client, article_id, writer)).status_code == 403
        assert (await client.get(path, params={"languages": "en"})).status_code == 200
        await switch("comments_posting", True)
        await switch("comments", False)
        assert (await _post(client, article_id, writer)).status_code == 404
        assert (await client.get(path, params={"languages": "en"})).status_code == 404
        admin = await make_beta_headers(session, role="admin")
        seen = await client.get(path, params={"languages": "en"}, headers=admin)
        assert seen.status_code == 200


class TestReplies:
    async def test_two_levels_and_who_is_answered(
        self, client: AsyncClient, session: AsyncSession, article_id: int
    ) -> None:
        ana, bea, cal = [await _trusted(session, n) for n in ("Ana", "Bea", "Cal")]
        root = (await _post(client, article_id, ana)).json()["id"]
        first = (await _post(client, article_id, bea, "One", reply_to_id=root)).json()
        second = (await _post(client, article_id, cal, "Two", reply_to_id=first["id"])).json()
        assert first["thread_id"] == second["thread_id"] == root
        page = await _read(client, f"/v1/comments/{root}/replies")
        assert [(c["author_name"], c["reply_to_name"]) for c in page["items"]] == [
            ("Bea", None),
            ("Cal", "Bea"),
        ]
        [thread] = (await _read(client, f"/v1/articles/{article_id}/comments"))["items"]
        assert (thread["id"], thread["reply_count"]) == (root, 2)

    async def test_cannot_answer_what_is_not_there(
        self, client: AsyncClient, session: AsyncSession, article_id: int
    ) -> None:
        writer = await _trusted(session)
        held = await _add(session, article_id, writer, status="held")
        assert (await _post(client, article_id, writer, reply_to_id=held)).status_code == 404
        elsewhere = (
            await session.scalars(select(Comment.id).where(Comment.article_id != article_id))
        ).one()
        await session.rollback()
        assert (await _post(client, article_id, writer, reply_to_id=elsewhere)).status_code == 422

    async def test_removing_a_comment_takes_its_thread_and_deleting_does_not(
        self, client: AsyncClient, session: AsyncSession, article_id: int
    ) -> None:
        writer = await _trusted(session)
        removed = await _add(session, article_id, writer, status="removed")
        await _add(session, article_id, writer, thread_id=removed)
        root = await _add(session, article_id, writer, body="Secret")
        await _add(session, article_id, writer, thread_id=root)
        alone = await _add(session, article_id, writer)
        for comment_id in (root, alone):
            gone = await client.delete(f"/v1/comments/{comment_id}", headers=_headers(writer))
            assert gone.status_code == 204

        [shown] = (await _read(client, f"/v1/articles/{article_id}/comments"))["items"]
        assert (shown["id"], shown["deleted"], shown["body"]) == (root, True, "")
        assert shown["author_name"] is None
        assert len((await _read(client, f"/v1/comments/{root}/replies"))["items"]) == 1
        hidden = await client.get(f"/v1/comments/{removed}/replies", params={"languages": "en"})
        assert hidden.status_code == 404


class TestChanging:
    async def test_editing(
        self, client: AsyncClient, session: AsyncSession, article_id: int
    ) -> None:
        writer = await _trusted(session)
        comment_id = (await _post(client, article_id, writer)).json()["id"]

        async def edit(body: str, who: UUID = writer) -> Response:
            return await client.patch(
                f"/v1/comments/{comment_id}", json={"body": body}, headers=_headers(who)
            )

        same = (await edit("A fair point")).json()
        assert (same["edited"], same["status"]) == (False, "visible")
        changed = (await edit("A better point")).json()
        assert (changed["body"], changed["edited"], changed["status"]) == (
            "A better point",
            True,
            "visible",
        )
        assert (await edit("Mine now", await _trusted(session, "Bea"))).status_code == 404
        # What would have been held when posted is held when edited in.
        assert (await edit("Go to www.example.com")).json()["status"] == "held"
        await session.execute(
            update(Comment)
            .where(Comment.id == comment_id)
            .values(created_at=datetime.now(UTC) - timedelta(minutes=16))
        )
        await session.commit()
        assert (await edit("Too late")).status_code == 409

    async def test_a_blocked_writer_can_delete_but_not_edit_or_post(
        self, client: AsyncClient, session: AsyncSession, article_id: int
    ) -> None:
        writer = await _trusted(session)
        comment_id = await _add(session, article_id, writer, created_at=datetime.now(UTC))
        await session.execute(update(CommentAuthor).values(blocked_at=datetime.now(UTC)))
        await session.commit()
        path, headers = f"/v1/comments/{comment_id}", _headers(writer)
        assert (await _post(client, article_id, writer)).status_code == 403
        assert (await client.patch(path, json={"body": "x"}, headers=headers)).status_code == 403
        assert (await client.delete(path, headers=_headers(uuid4()))).status_code == 404
        assert (await client.delete(path, headers=headers)).status_code == 204
        assert (await client.delete(path, headers=headers)).status_code == 404

    async def test_a_like_counts_once_and_can_be_taken_back(
        self, client: AsyncClient, session: AsyncSession, article_id: int
    ) -> None:
        comment_id = await _add(session, article_id, await _trusted(session))
        held = await _add(session, article_id, await _trusted(session), status="held")
        reader = _headers(uuid4())
        path = f"/v1/articles/{article_id}/comments"
        for _ in range(2):
            liked = await client.put(f"/v1/comments/{comment_id}/like", headers=reader)
            assert liked.status_code == 204
        assert (await _read(client, path))["items"][0]["like_count"] == 1
        mine = await client.get(f"{path}/mine", headers=reader)
        assert mine.json()["liked_ids"] == [comment_id]
        assert (await client.put(f"/v1/comments/{held}/like", headers=reader)).status_code == 404
        await client.delete(f"/v1/comments/{comment_id}/like", headers=reader)
        assert (await _read(client, path))["items"][0]["like_count"] == 0


class TestReading:
    @pytest.mark.parametrize("sort", ["top", "newest"])
    async def test_pages_join_without_gaps(
        self, client: AsyncClient, session: AsyncSession, article_id: int, sort: str
    ) -> None:
        writer = await _trusted(session)
        ids = [await _add(session, article_id, writer) for _ in range(5)]
        # The oldest is answered twice, the next once: ties below them.
        for thread_id in (ids[0], ids[0], ids[1]):
            await _add(session, article_id, writer, thread_id=thread_id)
        newest = ids[::-1]
        expected = newest if sort == "newest" else [ids[0], ids[1], *newest[:3]]
        found: list[int] = []
        cursor = None
        for _ in range(3):
            params = {"cursor": cursor} if cursor else {}
            page = await _read(
                client, f"/v1/articles/{article_id}/comments", sort=sort, limit=2, **params
            )
            found += [item["id"] for item in page["items"]]
            cursor = page["next_cursor"]
        assert found == expected
        assert cursor is None

    async def test_replies_page_oldest_first(
        self, client: AsyncClient, session: AsyncSession, article_id: int
    ) -> None:
        writer = await _trusted(session)
        root = await _add(session, article_id, writer)
        ids = [await _add(session, article_id, writer, thread_id=root) for _ in range(3)]
        path = f"/v1/comments/{root}/replies"
        first = await _read(client, path, limit=2)
        rest = await _read(client, path, limit=2, cursor=first["next_cursor"])
        assert [c["id"] for c in first["items"] + rest["items"]] == ids

    async def test_other_languages_are_counted_not_shown(
        self, client: AsyncClient, session: AsyncSession, article_id: int
    ) -> None:
        writer = await _trusted(session)
        root = await _add(session, article_id, writer)
        for language in ("es", "es", "hi"):
            await _add(session, article_id, writer, language=language)
        await _add(session, article_id, writer, language="es", status="held")
        await _add(session, article_id, writer, language="hi", thread_id=root)
        path = f"/v1/articles/{article_id}/comments"
        page = await _read(client, path)
        assert [c["id"] for c in page["items"]] == [root]
        assert page["other_languages"] == [
            {"language": "es", "count": 2},
            {"language": "hi", "count": 1},
        ]
        assert len((await _read(client, path, languages="es"))["items"]) == 2
        replies = await _read(client, f"/v1/comments/{root}/replies")
        assert replies["items"] == []
        assert replies["other_languages"] == [{"language": "hi", "count": 1}]

    async def test_a_story_gathers_the_comments_on_its_articles(
        self, client: AsyncClient, session: AsyncSession, article_id: int
    ) -> None:
        writer = await _trusted(session)
        source = await make_source(session, slug="second")
        second = await make_article(session, source)
        taken_down = await make_article(session, source)
        taken_down.removed_at = datetime.now(UTC)
        story = StoryCluster(
            title="A story", first_seen_at=datetime.now(UTC), last_seen_at=datetime.now(UTC)
        )
        session.add(story)
        await session.flush()
        ids = [article_id, second.id, taken_down.id]
        await session.execute(
            update(Article).where(Article.id.in_(ids)).values(story_cluster_id=story.id)
        )
        await session.commit()
        story_id = story.id
        first, other, _ = [await _add(session, i, writer) for i in ids]
        path = f"/v1/stories/{story_id}/comments"
        page = await _read(client, path, sort="newest")
        assert [c["id"] for c in page["items"]] == [other, first]
        mine = await client.get(f"{path}/mine", headers=_headers(writer))
        assert [c["id"] for c in mine.json()["comments"]] == [other, first]
        missing = await client.get("/v1/stories/999999/comments", params={"languages": "en"})
        assert missing.status_code == 404

    async def test_bad_requests(self, client: AsyncClient, article_id: int) -> None:
        path = f"/v1/articles/{article_id}/comments"
        assert (await client.get(path)).status_code == 422
        for params in ({"languages": ""}, {"languages": "en", "cursor": "nonsense"}):
            assert (await client.get(path, params=params)).status_code == 422
        missing = await client.get("/v1/articles/999999/comments", params={"languages": "en"})
        assert missing.status_code == 404


class TestCounts:
    async def test_cards_and_the_heading_count_what_readers_can_open(
        self, client: AsyncClient, session: AsyncSession, article_id: int
    ) -> None:
        """A story's articles share one number; hidden comments, and replies
        under them, are not in it."""
        writer = await _writer(session)
        now = datetime.now(UTC)
        story = StoryCluster(
            title="Bridge", first_seen_at=now, last_seen_at=now, article_count=2, source_count=2
        )
        session.add(story)
        first = await session.get_one(Article, article_id)
        second = await make_article(session, await make_source(session, slug="second"))
        alone = await make_article(session, await make_source(session, slug="alone"))
        await session.flush()
        first.story_cluster_id = second.story_cluster_id = story.id
        await session.commit()

        thread = await _add(session, article_id, writer)
        await _add(session, article_id, writer, thread_id=thread, language="hi")
        await _add(session, article_id, writer, thread_id=thread, status="held")
        gone = await _add(session, second.id, writer, status="deleted", body="")
        await _add(session, second.id, writer, thread_id=gone)
        hidden = await _add(session, second.id, writer, status="removed")
        await _add(session, second.id, writer, thread_id=hidden)

        async def counts() -> dict[int, int | None]:
            page = (await client.get("/v1/articles", params={"languages": "en"})).json()
            return {item["id"]: item["comment_count"] for item in page["items"]}

        assert await counts() == {article_id: 3, second.id: 3, alone.id: 0}
        discover = (await client.get("/v1/discover", params={"view": "top"})).json()["items"]
        assert {item["article"]["comment_count"] for item in discover} == {3, 0}
        on_story = await _read(client, f"/v1/stories/{story.id}/comments")
        assert on_story["total"] == 3
        assert (await _read(client, f"/v1/articles/{article_id}/comments"))["total"] == 2
        assert (await _read(client, f"/v1/comments/{thread}/replies"))["total"] is None

        await session.execute(
            update(FeatureFlag).where(FeatureFlag.key == "comments").values(enabled=False)
        )
        await session.commit()
        assert set((await counts()).values()) == {None}
        # An admin sees them before everyone does, on cards as on the page.
        for role, expected in (("admin", {3, 0}), ("reader", {None})):
            headers = await make_beta_headers(session, role=role)
            for view in ("top", "for_you"):
                page = await client.get("/v1/discover", params={"view": view}, headers=headers)
                shown = {item["article"]["comment_count"] for item in page.json()["items"]}
                assert shown == expected, (role, view)


class TestCleanBody:
    def test_tidies_without_changing_words(self) -> None:
        assert clean_body("  One\r\n\r\n\r\n \nTwo  ") == "One\n\nTwo"
        assert clean_body("a\u202eb\u200bc\x00") == "abc"
        assert clean_body("क्\u200dष") == "क्\u200dष"

    @pytest.mark.parametrize("body", ["", "\u200b\u200b", "\u200d \u200c"])
    def test_refuses_what_would_look_empty(self, body: str) -> None:
        with pytest.raises(ValidationError):
            clean_body(body)
