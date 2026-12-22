"""Comments: public names, and who the database lets read and write what."""

from __future__ import annotations

import importlib.util
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from httpx import AsyncClient
from justnews_testing.auth import make_access_token
from justnews_testing.factories import make_article, make_source
from sqlalchemy import select, text, update
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from justnews_api.services.comments import name_key, validate_name
from justnews_core.db import set_current_user, set_job
from justnews_core.errors import ValidationError
from justnews_core.models import Comment, CommentAuthor, UserProfile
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
