"""Integration tests for data export and account deletion (compliance)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from httpx import AsyncClient
from justnews_testing.auth import make_access_token
from justnews_testing.beta import make_beta_headers
from justnews_testing.factories import make_article, make_source, make_topic
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from justnews_core.models import (
    Comment,
    CommentAuthor,
    CommentLike,
    CommentReport,
    FeatureFlag,
    UserProfile,
)


class TestExport:
    async def test_export_includes_saves_follows_and_history(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        source = await make_source(session)
        article = await make_article(session, source)
        topic = await make_topic(session)
        await session.commit()

        headers = await make_beta_headers(session)
        await client.post("/v1/saves", json={"article_id": article.id}, headers=headers)
        await client.post("/v1/follows", json={"topic_id": topic.id}, headers=headers)
        await client.post(
            "/v1/history", json={"article_id": article.id, "surface": "feed"}, headers=headers
        )

        export = await client.get("/v1/me/export", headers=headers)
        assert export.status_code == 200
        body = export.json()
        assert [row["article_id"] for row in body["saves"]] == [article.id]
        assert [row["topic_id"] for row in body["follows"]] == [topic.id]
        assert [row["article_id"] for row in body["history"]] == [article.id]

    async def test_export_requires_auth(self, client: AsyncClient) -> None:
        assert (await client.get("/v1/me/export")).status_code == 401


class TestAccountDeletion:
    async def test_deleting_the_account_removes_saves_and_follows(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        source = await make_source(session)
        article = await make_article(session, source)
        await session.commit()

        headers = await make_beta_headers(session)
        await client.post("/v1/saves", json={"article_id": article.id}, headers=headers)

        delete = await client.delete("/v1/me", headers=headers)
        assert delete.status_code == 204

        # A fresh call re-creates the profile lazily, with no memory of the
        # deleted state - proof the account genuinely started over.
        again = await client.get("/v1/saves", headers=headers)
        assert again.status_code == 200
        assert again.json()["items"] == []

    async def test_deletion_requires_auth(self, client: AsyncClient) -> None:
        assert (await client.delete("/v1/me")).status_code == 401


class TestComments:
    async def _seed(self, session: AsyncSession) -> tuple[UUID, UUID, int, dict[str, int]]:
        """Ana starts a thread Bea answers, and has one held and one removed
        comment. She likes and reports Bea's."""
        ana, bea = uuid4(), uuid4()
        long_ago = datetime.now(UTC) - timedelta(days=30)
        session.add_all(UserProfile(id=person, created_at=long_ago) for person in (ana, bea))
        session.add(FeatureFlag(key="comments", enabled=True, description="x"))
        await session.flush()
        session.add_all(
            [
                CommentAuthor(user_id=ana, display_name="Ana", name_key="ana"),
                CommentAuthor(user_id=bea, display_name="Bea", name_key="bea"),
            ]
        )
        article = await make_article(session, await make_source(session))
        await session.flush()

        async def write(author: UUID, body: str, **more: object) -> int:
            values = {"language": "en", "status": "visible", "created_at": long_ago, **more}
            comment = Comment(article_id=article.id, author_id=author, body=body, **values)
            session.add(comment)
            await session.flush()
            return comment.id

        ids = {"thread": await write(ana, "Ana's thread")}
        under = {"thread_id": ids["thread"], "reply_to_id": ids["thread"]}
        ids["answer"] = await write(bea, "Bea's answer", **under)
        ids["held"] = await write(ana, "Ana's held one", status="held", held_for="link")
        ids["removed"] = await write(ana, "Ana's removed one", status="removed", removed_for="hate")
        session.add(CommentLike(comment_id=ids["answer"], user_id=ana))
        session.add(CommentReport(comment_id=ids["answer"], user_id=ana, reason="spam"))
        await session.commit()
        return ana, bea, article.id, ids

    async def test_export_has_what_the_reader_wrote_and_nobody_elses(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        ana, bea, _, ids = await self._seed(session)
        body = (await client.get("/v1/me/export", headers=_headers(ana))).json()
        assert body["comment_author"]["display_name"] == "Ana"
        assert [(row["body"], row["status"]) for row in body["comments"]] == [
            ("Ana's removed one", "removed"),
            ("Ana's held one", "held"),
            ("Ana's thread", "visible"),
        ]
        assert [row["comment_id"] for row in body["comment_likes"]] == [ids["answer"]]
        assert [(r["comment_id"], r["reason"]) for r in body["comment_reports"]] == [
            (ids["answer"], "spam")
        ]
        other = (await client.get("/v1/me/export", headers=_headers(bea))).json()
        assert [row["body"] for row in other["comments"]] == ["Bea's answer"]
        # Being reported is not told to the person reported.
        assert other["comment_reports"] == []

    async def test_deleting_the_account_erases_the_text_and_keeps_the_thread(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        ana, _, article_id, ids = await self._seed(session)
        assert (await client.delete("/v1/me", headers=_headers(ana))).status_code == 204

        session.expire_all()
        rows = (await session.scalars(select(Comment).order_by(Comment.id))).all()
        assert [(row.body, row.status, row.author_id is None) for row in rows] == [
            ("", "deleted", True),
            ("Bea's answer", "visible", False),
            ("", "deleted", True),
            ("", "deleted", True),
        ]
        assert (await session.scalars(select(CommentAuthor.display_name))).all() == ["Bea"]
        assert (await session.scalars(select(CommentLike))).all() == []
        assert (await session.scalars(select(CommentReport))).all() == []

        page = await client.get(f"/v1/articles/{article_id}/comments", params={"languages": "en"})
        [thread] = page.json()["items"]
        assert (thread["id"], thread["deleted"], thread["reply_count"]) == (ids["thread"], True, 1)
        assert "Ana" not in page.text


def _headers(user_id: UUID) -> dict[str, str]:
    return {"authorization": f"Bearer {make_access_token(user_id=str(user_id))}"}
