"""Comments: public names, and who the database lets read and write what."""

from __future__ import annotations

import importlib.util
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from httpx import AsyncClient
from justnews_testing.auth import make_access_token
from justnews_testing.beta import make_beta_headers
from justnews_testing.factories import make_article, make_source
from sqlalchemy import select, text, update
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from justnews_api.services import comment_moderation
from justnews_api.services import comments as service
from justnews_api.services import users as users_service
from justnews_api.services.comment_words import has_listed_word
from justnews_api.services.comments import name_key, validate_name
from justnews_core.db import set_current_user, set_job
from justnews_core.errors import (
    AuthorizationError,
    ConflictError,
    QuotaExceededError,
    ValidationError,
)
from justnews_core.models import (
    AdminAuditLog,
    Comment,
    CommentAuthor,
    CommentReport,
    FeatureFlag,
    UserProfile,
)
from justnews_core.settings import Settings


def _reader() -> dict[str, str]:
    return {"authorization": f"Bearer {make_access_token(user_id=str(uuid4()))}"}


async def _name(client: AsyncClient, headers: dict[str, str], name: str) -> int:
    response = await client.put(
        "/v1/me/comment-author", json={"display_name": name}, headers=headers
    )
    return response.status_code


class TestName:
    async def test_is_chosen_then_kept_and_can_change(self, client: AsyncClient) -> None:
        headers = _reader()
        before = await client.get("/v1/me/comment-author", headers=headers)
        assert before.json() == {"display_name": None, "blocked": False}
        assert await _name(client, headers, "  Ana   Ruiz ") == 200
        after = await client.get("/v1/me/comment-author", headers=headers)
        assert after.json() == {"display_name": "Ana Ruiz", "blocked": False}
        # The same reader may respell their own name.
        assert await _name(client, headers, "ana.ruiz") == 200

    async def test_two_readers_cannot_look_like_one(self, client: AsyncClient) -> None:
        first, second = _reader(), _reader()
        assert await _name(client, first, "Ana Ruiz") == 200
        response = await client.put(
            "/v1/me/comment-author", json={"display_name": "ANA_RUIZ"}, headers=second
        )
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "conflict"
        # The refusal leaves the second reader able to choose another.
        assert await _name(client, second, "Ana Ruiz 2") == 200

    async def test_needs_sign_in(self, client: AsyncClient) -> None:
        assert (await client.get("/v1/me/comment-author")).status_code == 401
        assert await _name(client, {}, "Ana Ruiz") == 401

    @pytest.mark.parametrize("name", ["सौम्या सुमन", "José O'Neil", "क्‍षमा", "ana-ruiz_9"])
    def test_accepts_names_in_any_script(self, name: str) -> None:
        assert validate_name(name)[0]

    @pytest.mark.parametrize(
        "name",
        [
            "ab",
            "x" * 31,
            "12345",
            "Admin",
            "J.u.s.t News",
            "Mod",
            "a<b>c",
            "Ana 🎉",
            "Ana\u202eziuR",
        ],
    )
    def test_refuses(self, name: str) -> None:
        with pytest.raises(ValidationError):
            validate_name(name)

    def test_full_width_letters_are_the_same_name(self) -> None:
        assert name_key("\uff21na Ruiz") == name_key("ana ruiz")


async def _switch(session: AsyncSession, **flags: bool) -> None:
    session.add_all(FeatureFlag(key=k, enabled=v, description=k) for k, v in flags.items())
    await session.commit()


async def _writer(session: AsyncSession, *, days_old: int = 30) -> UUID:
    writer = uuid4()
    session.add(UserProfile(id=writer, created_at=datetime.now(UTC) - timedelta(days=days_old)))
    await session.flush()
    session.add(CommentAuthor(user_id=writer, display_name="Ana", name_key=str(writer)))
    await session.commit()
    return writer


async def _comment(session: AsyncSession, writer: UUID, body: str = "Hello", **values: Any) -> int:
    slug = f"source-{uuid4()}"
    article = await make_article(session, await make_source(session, slug=slug))
    comment = Comment(
        article_id=article.id,
        author_id=writer,
        body=body,
        language="en",
        **{"status": "visible", "created_at": datetime.now(UTC) - timedelta(hours=1), **values},
    )
    session.add(comment)
    await session.commit()
    return comment.id


async def _status(session: AsyncSession, comment_id: int) -> tuple[str, str | None]:
    row = await session.execute(
        select(Comment.status, Comment.held_for).where(Comment.id == comment_id)
    )
    found = row.one()
    await session.rollback()
    return found.status, found.held_for


class TestReporting:
    async def _report(self, client: AsyncClient, comment_id: int, headers: dict[str, str]) -> int:
        response = await client.post(
            f"/v1/comments/{comment_id}/report", json={"reason": "spam"}, headers=headers
        )
        return response.status_code

    async def test_three_readers_hide_it_and_one_reader_cannot(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        await _switch(session, comments=True)
        comment_id = await _comment(session, await _writer(session))
        persistent = _reader()
        for _ in range(4):
            assert await self._report(client, comment_id, persistent) == 204
        assert await self._report(client, comment_id, _reader()) == 204
        assert await _status(session, comment_id) == ("visible", None)
        assert await self._report(client, comment_id, _reader()) == 204
        assert await _status(session, comment_id) == ("held", "reports")

    async def test_refusals(self, client: AsyncClient, session: AsyncSession) -> None:
        await _switch(session, comments=True)
        writer = await _writer(session)
        shown = await _comment(session, writer)
        held = await _comment(session, writer, status="held")
        own = {"authorization": f"Bearer {make_access_token(user_id=str(writer))}"}
        assert await self._report(client, shown, own) == 422
        assert await self._report(client, held, _reader()) == 404
        assert await self._report(client, 999_999, _reader()) == 404
        assert await self._report(client, shown, {}) == 401
        bad = await client.post(
            f"/v1/comments/{shown}/report", json={"reason": "bored"}, headers=_reader()
        )
        assert bad.status_code == 422

    @pytest.mark.parametrize("reason", service.REPORT_REASONS)
    async def test_every_reason_is_accepted(
        self, client: AsyncClient, session: AsyncSession, reason: str
    ) -> None:
        await _switch(session, comments=True)
        comment_id = await _comment(session, await _writer(session))
        response = await client.post(
            f"/v1/comments/{comment_id}/report", json={"reason": reason}, headers=_reader()
        )
        assert response.status_code == 204

    async def test_switched_off_only_admins_know_it_exists(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        comment_id = await _comment(session, await _writer(session))
        admin = await make_beta_headers(session, role="admin")
        # No row for the switch reads as off, and so does an off one.
        assert await self._report(client, comment_id, _reader()) == 404
        await _switch(session, comments=False)
        assert await self._report(client, comment_id, _reader()) == 404
        assert await self._report(client, comment_id, admin) == 204


class TestAlert:
    """The condition Supabase checks before it sends an email. It lives in the
    timer's SQL, where a renamed column would otherwise silence it unnoticed."""

    async def _alerts(self, session: AsyncSession, at: datetime) -> bool:
        schedule = Path(__file__).parents[2] / "infra" / "supabase" / "schedule.sql"
        job = schedule.read_text().split("'comment-alert',")[1].split("$job$")[1]
        condition = job.split("where exists (", 1)[1].rsplit(")", 1)[0]
        assert "now()" in condition
        sql = condition.replace("now()", f"timestamptz '{at.isoformat()}'")
        connection = await session.connection()
        found = await connection.exec_driver_sql(f"SELECT EXISTS ({sql})")
        return bool(found.scalar_one())

    async def _times(self, session: AsyncSession) -> list[str]:
        """When, in the hour after 12:00, it speaks up. It runs at :02, :12, …"""
        start = datetime(2026, 12, 20, 12, 2, tzinfo=UTC)
        runs = [start + timedelta(minutes=10 * n) for n in range(6)]
        return [f"{run:%H:%M}" for run in runs if await self._alerts(session, run)]

    async def test_says_so_once_when_a_comment_is_held(self, session: AsyncSession) -> None:
        writer = await _writer(session)
        # Exactly on the boundary, which belongs to one run and not two.
        written = datetime(2026, 12, 20, 12, 10, tzinfo=UTC)
        await _comment(session, writer, status="held", held_for="first", created_at=written)
        assert await self._times(session) == ["12:22"]

    async def test_says_so_when_an_old_comment_is_reported_until_it_is_reviewed(
        self, session: AsyncSession
    ) -> None:
        old = datetime(2026, 12, 1, tzinfo=UTC)
        comment_id = await _comment(session, await _writer(session), created_at=old)
        assert await self._times(session) == []
        report = CommentReport(
            comment_id=comment_id,
            user_id=await _writer(session),
            reason="abuse",
            created_at=datetime(2026, 12, 20, 12, 34, 56, tzinfo=UTC),
        )
        session.add(report)
        await session.commit()
        assert await self._times(session) == ["12:42"]
        report.reviewed_at = datetime.now(UTC)
        await session.commit()
        assert await self._times(session) == []

    async def test_reminds_once_each_morning_while_anything_waits(
        self, session: AsyncSession
    ) -> None:
        old = datetime(2026, 12, 1, tzinfo=UTC)
        comment_id = await _comment(session, await _writer(session), status="held", created_at=old)
        day = [
            datetime(2026, 12, 20, h, m, tzinfo=UTC) for h in range(24) for m in range(2, 60, 10)
        ]
        assert [f"{at:%H:%M}" for at in day if await self._alerts(session, at)] == ["03:32"]
        await session.execute(
            update(Comment).where(Comment.id == comment_id).values(status="removed")
        )
        await session.commit()
        assert not await self._alerts(session, day[21])


class TestReviewQueue:
    async def test_pages_oldest_first_with_what_a_decision_needs(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        writer = await _writer(session)
        parent = await _comment(session, writer, "The original")
        first = await _comment(
            session, writer, "One", status="held", held_for="first", reply_to_id=parent
        )
        second = await _comment(session, writer, "Two", status="held", held_for="link")
        reporter = await _writer(session)
        session.add(CommentReport(comment_id=first, user_id=reporter, reason="spam"))
        await session.commit()
        admin = await make_beta_headers(session, role="admin")

        page = (await client.get("/v1/admin/comments?limit=1", headers=admin)).json()
        assert [item["id"] for item in page["items"]] == [first]
        item = page["items"][0]
        assert item["reply_to_body"] == "The original"
        assert item["report_reasons"] == ["spam"]
        assert item["author_name"] == "Ana"
        rest = await client.get(
            "/v1/admin/comments", params={"cursor": page["next_cursor"]}, headers=admin
        )
        assert [item["id"] for item in rest.json()["items"]] == [second]
        assert rest.json()["next_cursor"] is None

    async def test_one_report_is_enough_to_be_listed_while_it_still_shows(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        await _switch(session, comments=True)
        writer = await _writer(session)
        await _comment(session, writer, "Nobody minds this one")
        comment_id = await _comment(session, writer)
        admin = await make_beta_headers(session, role="admin")
        await client.post(
            f"/v1/comments/{comment_id}/report", json={"reason": "private"}, headers=_reader()
        )

        [item] = (await client.get("/v1/admin/comments", headers=admin)).json()["items"]
        assert (item["id"], item["status"], item["held_for"]) == (comment_id, "visible", None)
        assert item["report_reasons"] == ["private"]

        await client.post(
            f"/v1/admin/comments/{comment_id}/decision",
            json={"decision": "approve"},
            headers=admin,
        )
        assert (await client.get("/v1/admin/comments", headers=admin)).json()["items"] == []
        assert await _status(session, comment_id) == ("visible", None)

    async def test_readers_are_refused(self, client: AsyncClient, session: AsyncSession) -> None:
        comment_id = await _comment(session, await _writer(session), status="held")
        reader = _reader()
        assert (await client.get("/v1/admin/comments", headers=reader)).status_code == 403
        decision = await client.post(
            f"/v1/admin/comments/{comment_id}/decision",
            json={"decision": "approve"},
            headers=reader,
        )
        assert decision.status_code == 403
        blocked = await client.get("/v1/admin/comment-authors/blocked", headers=reader)
        assert blocked.status_code == 403
        unblock = await client.delete(f"/v1/admin/comment-authors/{uuid4()}/block", headers=reader)
        assert unblock.status_code == 403

    async def test_approving_shows_it_and_starts_the_reports_over(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        await _switch(session, comments=True)
        comment_id = await _comment(session, await _writer(session))
        admin = await make_beta_headers(session, role="admin")

        async def report() -> None:
            response = await client.post(
                f"/v1/comments/{comment_id}/report", json={"reason": "abuse"}, headers=_reader()
            )
            assert response.status_code == 204

        for _ in range(3):
            await report()
        decided = await client.post(
            f"/v1/admin/comments/{comment_id}/decision",
            json={"decision": "approve"},
            headers=admin,
        )
        assert decided.json() == {"id": comment_id, "status": "visible"}
        assert await _status(session, comment_id) == ("visible", None)
        await report()
        assert await _status(session, comment_id) == ("visible", None)

    async def test_block_removes_it_stops_the_writer_and_can_be_undone(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        await _switch(session, comments_posting=True)
        writer = await _writer(session)
        comment_id = await _comment(session, writer, "My words", status="held", held_for="first")
        admin = await make_beta_headers(session, role="admin")
        await client.post(
            f"/v1/admin/comments/{comment_id}/decision",
            json={"decision": "block", "reason": "abuse"},
            headers=admin,
        )
        assert await _status(session, comment_id) == ("removed", None)
        with pytest.raises(AuthorizationError):
            await service.require_may_post(session, writer)
        await session.rollback()

        listed = await client.get("/v1/admin/comment-authors/blocked", headers=admin)
        assert [row["user_id"] for row in listed.json()] == [str(writer)]
        undone = await client.delete(f"/v1/admin/comment-authors/{writer}/block", headers=admin)
        assert undone.status_code == 204
        assert (await service.require_may_post(session, writer)).blocked_at is None

        log = (await session.scalars(select(AdminAuditLog).order_by(AdminAuditLog.id))).all()
        assert [row.action for row in log] == ["comment.block", "comment_author.unblock"]
        assert "My words" not in str([row.details for row in log])

    async def test_a_removal_needs_a_reason_and_only_its_writer_is_told(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        await _switch(session, comments=True)
        writer = await _writer(session)
        comment_id = await _comment(session, writer)
        article_id = await session.scalar(
            select(Comment.article_id).where(Comment.id == comment_id)
        )
        admin = await make_beta_headers(session, role="admin")
        own = {"authorization": f"Bearer {make_access_token(user_id=str(writer))}"}

        async def decide(**body: str) -> int:
            response = await client.post(
                f"/v1/admin/comments/{comment_id}/decision", json=body, headers=admin
            )
            return response.status_code

        async def told() -> tuple[str, str | None]:
            mine = await client.get(f"/v1/articles/{article_id}/comments/mine", headers=own)
            [comment] = mine.json()["comments"]
            return comment["status"], comment["removed_for"]

        assert await decide(decision="remove") == 422
        assert await decide(decision="block") == 422
        assert await decide(decision="remove", reason="other") == 422
        assert await told() == ("visible", None)
        assert await decide(decision="remove", reason="private") == 200
        assert await told() == ("removed", "private")
        shared = await client.get(f"/v1/articles/{article_id}/comments", params={"languages": "en"})
        assert "private" not in shared.text
        export = await client.get("/v1/me/export", headers=own)
        assert export.json()["comments"][0]["removed_for"] == "private"

        # Brought back, it is an ordinary comment again; and a removed one can
        # still be deleted by its writer.
        assert await decide(decision="approve", reason="private") == 200
        assert await told() == ("visible", None)
        assert await decide(decision="remove", reason="illegal") == 200
        gone = await client.delete(f"/v1/comments/{comment_id}", headers=own)
        assert gone.status_code == 204
        await session.rollback()
        assert await _status(session, comment_id) == ("deleted", None)

    async def test_a_deleted_comment_cannot_be_brought_back(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        comment_id = await _comment(session, await _writer(session), "", status="deleted")
        admin = await make_beta_headers(session, role="admin")
        response = await client.post(
            f"/v1/admin/comments/{comment_id}/decision",
            json={"decision": "approve"},
            headers=admin,
        )
        assert response.status_code == 409


class TestLimits:
    async def test_needs_the_switch_and_a_name(self, session: AsyncSession) -> None:
        writer = await _writer(session)
        with pytest.raises(AuthorizationError):
            await service.require_may_post(session, writer)
        await _switch(session, comments_posting=True)
        assert (await service.require_may_post(session, writer)).user_id == writer
        with pytest.raises(ConflictError):
            await service.require_may_post(session, uuid4())

    async def test_one_at_a_time(self, session: AsyncSession) -> None:
        await _switch(session, comments_posting=True)
        writer = await _writer(session)
        await _comment(session, writer, created_at=datetime.now(UTC) - timedelta(seconds=5))
        with pytest.raises(QuotaExceededError, match="seconds"):
            await service.require_may_post(session, writer)

    @pytest.mark.parametrize(("days_old", "allowed"), [(0, 5), (30, 30)])
    async def test_a_day_has_a_limit_and_deleting_does_not_reset_it(
        self, session: AsyncSession, days_old: int, allowed: int
    ) -> None:
        await _switch(session, comments_posting=True)
        writer = await _writer(session, days_old=days_old)
        for number in range(allowed - 1):
            await _comment(session, writer, "" if number % 2 else "x", **_kept(number))
        await service.require_may_post(session, writer)
        await _comment(session, writer)
        with pytest.raises(QuotaExceededError, match="today"):
            await service.require_may_post(session, writer)


def _kept(number: int) -> dict[str, str]:
    return {"status": "deleted" if number % 2 else "held"}


class TestHolding:
    async def test_first_then_shown_once_one_is_approved(self, session: AsyncSession) -> None:
        writer = await _writer(session)
        assert await service.reason_to_hold(session, writer, "A fair point") == "first"
        await _comment(session, writer, "Waiting", status="held")
        assert await service.reason_to_hold(session, writer, "A fair point") == "first"
        await _comment(session, writer, "Approved")
        assert await service.reason_to_hold(session, writer, "A fair point") is None
        assert await service.reason_to_hold(session, writer, "APPROVED") == "repeat"

    async def test_an_admin_does_not_wait_for_their_own_approval(
        self, session: AsyncSession
    ) -> None:
        writer = await _writer(session)
        await session.execute(
            update(UserProfile).where(UserProfile.id == writer).values(role="admin")
        )
        assert await service.reason_to_hold(session, writer, "A fair point") is None
        assert await service.reason_to_hold(session, writer, "see https://a.b") == "link"

    @pytest.mark.parametrize(
        ("body", "reason"),
        [
            ("see https://a.b", "link"),
            ("go to Example.COM now", "link"),
            ("bit.ly/abc", "link"),
            ("t.me/abc", "link"),
            ("That is the end.In my view it was 3.5 percent.", None),
            ("what an ASSHOLE", "words"),
            ("eres un cabrón", "words"),
            ("tu chutiya hai", "words"),
        ],
    )
    async def test_links_and_words(
        self, session: AsyncSession, body: str, reason: str | None
    ) -> None:
        writer = await _writer(session)
        await _comment(session, writer, "Approved")
        assert await service.reason_to_hold(session, writer, body) == reason

    def test_whole_words_only(self) -> None:
        assert not has_listed_word("Scunthorpe, a cono, a first class assessment")
        assert has_listed_word("हरामज़ादा।")
        assert has_listed_word("हरामजादा")

    def test_a_name_cannot_carry_one(self) -> None:
        with pytest.raises(ValidationError):
            validate_name("Ana Puta")


MIGRATION = Path(__file__).parents[1] / "migrations/versions/0023_comments.py"
TABLES = ("comment_authors", "comments", "comment_likes", "comment_reports")


@pytest.fixture
def access_rules(database: str, truncate: None) -> Iterator[None]:
    """The migration's own rules, on a schema the tests build without any."""
    spec = importlib.util.spec_from_file_location("migration_0023", MIGRATION)
    assert spec and spec.loader
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = sa.create_engine(str(Settings(database_url=database).sync_database_url))  # type: ignore[arg-type]
    with engine.begin() as connection:
        connection.execute(
            text(
                "DO $$ BEGIN CREATE ROLE rls_checked; "
                "EXCEPTION WHEN duplicate_object OR unique_violation THEN NULL; END $$"
            )
        )
        connection.execute(text("GRANT ALL ON ALL TABLES IN SCHEMA public TO rls_checked"))
        connection.execute(text("GRANT ALL ON ALL SEQUENCES IN SCHEMA public TO rls_checked"))
        connection.execute(
            text(
                "CREATE OR REPLACE FUNCTION is_current_user_admin() RETURNS boolean "
                "LANGUAGE sql STABLE AS $$ SELECT EXISTS (SELECT 1 FROM user_profiles "
                "WHERE id = NULLIF(current_setting('app.user_id', true), '')::uuid "
                "AND role = 'admin') $$"
            )
        )
        with Operations.context(MigrationContext.configure(connection)):
            migration.apply_access_rules()
    yield
    with engine.begin() as connection:
        for table in TABLES:
            policies = connection.scalars(
                text("SELECT policyname FROM pg_policies WHERE tablename = :t"), {"t": table}
            ).all()
            for policy in policies:
                connection.execute(text(f"DROP POLICY {policy} ON {table}"))
            connection.execute(text(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY"))
            connection.execute(text(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY"))
    engine.dispose()


@pytest.fixture
async def restricted(
    database: str, session: AsyncSession, access_rules: None
) -> AsyncIterator[AsyncSession]:
    """A session the rules apply to; the test server's own user is exempt."""
    engine = create_async_engine(
        database,
        poolclass=sa.pool.NullPool,
        connect_args={"server_settings": {"role": "rls_checked"}},
    )
    async with AsyncSession(engine) as restricted_session:
        yield restricted_session
    await engine.dispose()
    # An open read would make dropping the rules wait for ever.
    await session.rollback()


class TestAccessRules:
    async def _seed(self, session: AsyncSession) -> tuple[UUID, UUID, UUID]:
        writer, other, admin = uuid4(), uuid4(), uuid4()
        session.add_all([UserProfile(id=writer), UserProfile(id=other)])
        session.add(UserProfile(id=admin, role="admin"))
        await session.flush()
        session.add(CommentAuthor(user_id=writer, display_name="Ana", name_key="ana"))
        article = await make_article(session, await make_source(session))
        await session.flush()
        session.add_all(
            Comment(
                article_id=article.id,
                author_id=writer,
                body="" if status == "deleted" else status,
                language="en",
                status=status,
            )
            for status in ("visible", "held", "removed", "deleted")
        )
        await session.commit()
        return writer, other, admin

    async def _seen(self, session: AsyncSession, user_id: UUID | None) -> set[str]:
        await set_current_user(session, str(user_id) if user_id else None)
        seen = set((await session.scalars(select(Comment.status))).all())
        await session.rollback()
        return seen

    async def test_who_sees_what(self, session: AsyncSession, restricted: AsyncSession) -> None:
        writer, other, admin = await self._seed(session)
        everything = {"visible", "held", "removed", "deleted"}
        assert await self._seen(restricted, None) == {"visible", "deleted"}
        assert await self._seen(restricted, other) == {"visible", "deleted"}
        assert await self._seen(restricted, writer) == everything
        assert await self._seen(restricted, admin) == everything

    async def test_only_the_writer_an_admin_or_a_report_changes_a_comment(
        self, session: AsyncSession, restricted: AsyncSession
    ) -> None:
        writer, other, admin = await self._seed(session)
        hold = update(Comment).where(Comment.body == "visible").values(status="held")

        async def changed(user_id: UUID, job: str = "") -> int:
            await set_current_user(restricted, str(user_id))
            await set_job(restricted, job)
            result = await restricted.execute(hold)
            await restricted.rollback()
            return int(result.rowcount)  # type: ignore[attr-defined]

        assert await changed(other) == 0
        assert await changed(writer) == 1
        assert await changed(admin) == 1
        assert await changed(other, job="comment-report") == 1

    async def test_nobody_writes_under_another_name(
        self, session: AsyncSession, restricted: AsyncSession
    ) -> None:
        writer, other, _ = await self._seed(session)
        article_id = (await session.scalars(select(Comment.article_id).limit(1))).one()
        await set_current_user(restricted, str(other))
        restricted.add(
            Comment(
                article_id=article_id, author_id=writer, body="x", language="en", status="visible"
            )
        )
        with pytest.raises(ProgrammingError, match="row-level security"):
            await restricted.flush()
        await restricted.rollback()

    async def test_the_real_steps_work_under_the_rules(
        self, session: AsyncSession, restricted: AsyncSession
    ) -> None:
        """The other tests run as a user the rules do not apply to, so a rule
        that blocked our own code would pass them."""
        writer, other, admin = await self._seed(session)
        third = uuid4()
        session.add_all(
            [UserProfile(id=third), FeatureFlag(key="comments", enabled=True, description="x")]
        )
        await session.commit()
        comment_id = (
            await session.scalars(select(Comment.id).where(Comment.status == "visible"))
        ).one()
        await session.rollback()

        await set_current_user(restricted, str(other))
        assert (await service.set_name(restricted, other, "Bea")).display_name == "Bea"
        await restricted.commit()
        for reader in (other, third, admin):
            await set_current_user(restricted, str(reader))
            await service.report(restricted, user_id=reader, comment_id=comment_id, reason="spam")
            await restricted.commit()
        assert await _status(session, comment_id) == ("held", "reports")

        # Posting, liking, editing and deleting pass the rules too.
        session.add(FeatureFlag(key="comments_posting", enabled=True, description="x"))
        article_id = (await session.scalars(select(Comment.article_id).limit(1))).one()
        await session.commit()
        await set_current_user(restricted, str(other))
        posted = await service.post(
            restricted,
            user_id=other,
            article_id=article_id,
            body="Mine",
            language="en",
            reply_to_id=None,
        )
        assert posted.status == "held"
        edited = await service.edit(restricted, user_id=other, comment_id=posted.id, body="Ours")
        assert edited.body == "Ours"
        await service.delete(restricted, user_id=other, comment_id=posted.id)
        await restricted.commit()
        assert await _status(session, posted.id) == ("deleted", None)

        await set_current_user(restricted, str(admin))
        page = await comment_moderation.list_queue(
            restricted, admin_user_id=admin, cursor=None, limit=10
        )
        assert comment_id in [item.id for item in page.items]
        await comment_moderation.decide(
            restricted,
            admin_user_id=admin,
            comment_id=comment_id,
            decision="block",
            reason="spam",
        )
        await restricted.commit()
        blocked = await comment_moderation.list_blocked(restricted)
        assert [author.user_id for author in blocked] == [writer]
        await restricted.rollback()
        assert await _status(session, comment_id) == ("removed", None)

        # Deleting an account empties what the database hides from others too.
        await set_current_user(restricted, str(writer))
        await users_service.delete_account(restricted, writer)
        await restricted.commit()
        left = await session.execute(select(Comment.body, Comment.status).distinct())
        assert left.all() == [("", "deleted")]
