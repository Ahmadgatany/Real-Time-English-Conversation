import asyncio

import pytest
from alembic import command
from sqlalchemy import inspect, select, text

from app.core.config import Settings
from app.db.database import create_database
from app.db.migrations import (
    BASELINE_REVISION,
    HEAD_REVISION,
    migration_config,
    run_database_migrations,
    verify_database_migrations,
)
from app.db.models import Base, Conversation, EvaluationRecord, Message, User


def _database(tmp_path, name: str):
    engine, factory = create_database(
        Settings(database_url=f"sqlite+aiosqlite:///{tmp_path / name}")
    )
    return engine, factory


async def _revision(engine) -> str | None:
    async with engine.connect() as connection:
        names = await connection.run_sync(lambda sync: inspect(sync).get_table_names())
        if "alembic_version" not in names:
            return None
        return await connection.scalar(text("SELECT version_num FROM alembic_version"))


def test_fresh_database_migrates_to_head_idempotently(tmp_path):
    async def scenario():
        engine, _ = _database(tmp_path, "fresh.db")
        try:
            await run_database_migrations(engine)
            await run_database_migrations(engine)
            await verify_database_migrations(engine)
            assert await _revision(engine) == HEAD_REVISION
            async with engine.connect() as connection:
                tables = set(await connection.run_sync(lambda sync: inspect(sync).get_table_names()))
                columns = await connection.run_sync(
                    lambda sync: {column["name"] for column in inspect(sync).get_columns("conversations")}
                )
            assert set(Base.metadata.tables).issubset(tables)
            assert {"exam_config", "exam_state"}.issubset(columns)
        finally:
            await engine.dispose()

    asyncio.run(scenario())


def test_pre_ielts_schema_is_adopted_upgraded_and_data_is_preserved(tmp_path):
    async def scenario():
        engine, factory = _database(tmp_path, "pre-ielts.db")
        user_id, conversation_id, evaluation_id = "user-legacy", "conversation-legacy", "evaluation-legacy"
        try:
            config = migration_config(engine.url.render_as_string(hide_password=False))
            await asyncio.to_thread(command.upgrade, config, BASELINE_REVISION)
            async with engine.begin() as connection:
                await connection.execute(
                    text("""INSERT INTO users
                    (id,email,password_hash,display_name,preferences,created_at)
                    VALUES (:id,:email,:hash,:name,:preferences,:created)"""),
                    {"id": user_id, "email": "legacy@example.com", "hash": "hash", "name": "Legacy",
                     "preferences": "{}", "created": "2025-01-01T00:00:00"},
                )
                await connection.execute(
                    text("""INSERT INTO conversations
                    (id,user_id,topic,mode,started_at,ended_at,duration_seconds,summary,feedback)
                    VALUES (:id,:user_id,:topic,:mode,:started,NULL,0,NULL,:feedback)"""),
                    {"id": conversation_id, "user_id": user_id, "topic": "Saved IELTS",
                     "mode": "ielts", "started": "2025-01-01T00:00:00", "feedback": "{}"},
                )
                await connection.execute(
                    text("""INSERT INTO messages
                    (id,conversation_id,role,text,created_at,sequence)
                    VALUES ('answer-1',:conversation,'user','My answer','2025-01-01T00:01:00',1)"""),
                    {"conversation": conversation_id},
                )
                await connection.execute(
                    text("""INSERT INTO evaluation_records
                    (id,conversation_id,scores,metrics,feedback,recommendations,coach_exercises,
                     is_ai_estimate,created_at)
                    VALUES (:id,:conversation,'{}','{}','{}','[]','[]',1,'2025-01-01T00:02:00')"""),
                    {"id": evaluation_id, "conversation": conversation_id},
                )
                await connection.execute(text("DROP TABLE alembic_version"))

            await run_database_migrations(engine)
            await verify_database_migrations(engine)
            assert await _revision(engine) == HEAD_REVISION
            async with factory() as session:
                user = await session.get(User, user_id)
                conversation = await session.get(Conversation, conversation_id)
                messages = list((await session.scalars(select(Message))).all())
                evaluation = await session.get(EvaluationRecord, evaluation_id)
            assert user.email == "legacy@example.com"
            assert conversation.topic == "Saved IELTS"
            assert conversation.exam_config is None
            assert conversation.exam_state is None
            assert [(message.role, message.text) for message in messages] == [("user", "My answer")]
            assert evaluation.conversation_id == conversation_id
        finally:
            await engine.dispose()

    asyncio.run(scenario())


def test_existing_bootstrap_schema_with_ielts_columns_is_adopted_without_recreating_data(tmp_path):
    async def scenario():
        engine, factory = _database(tmp_path, "bootstrapped.db")
        try:
            async with engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)
            async with factory() as session:
                user = User(email="bootstrap@example.com", password_hash="hash", display_name="Existing")
                session.add(user)
                await session.flush()
                conversation = Conversation(
                    user_id=user.id, topic="Saved practice", mode="ielts",
                    exam_config={"mode": "practice", "parts": [2]},
                    exam_state={"state": "LONG_TURN", "answers": []},
                )
                session.add(conversation)
                await session.commit()
                conversation_id = conversation.id

            await run_database_migrations(engine)
            await verify_database_migrations(engine)
            async with factory() as session:
                conversation = await session.get(Conversation, conversation_id)
            assert conversation.topic == "Saved practice"
            assert conversation.exam_config["parts"] == [2]
            assert conversation.exam_state["state"] == "LONG_TURN"
            assert await _revision(engine) == HEAD_REVISION
        finally:
            await engine.dispose()

    asyncio.run(scenario())


def test_partially_bootstrapped_ielts_schema_adds_only_the_missing_column(tmp_path):
    async def scenario():
        engine, _ = _database(tmp_path, "partial-bootstrap.db")
        try:
            config = migration_config(engine.url.render_as_string(hide_password=False))
            await asyncio.to_thread(command.upgrade, config, BASELINE_REVISION)
            async with engine.begin() as connection:
                await connection.execute(
                    text("ALTER TABLE conversations ADD COLUMN exam_config JSON")
                )
                await connection.execute(text("DROP TABLE alembic_version"))

            await run_database_migrations(engine)
            await verify_database_migrations(engine)
            async with engine.connect() as connection:
                columns = await connection.run_sync(
                    lambda sync: {column["name"] for column in inspect(sync).get_columns("conversations")}
                )
            assert {"exam_config", "exam_state"}.issubset(columns)
            assert await _revision(engine) == HEAD_REVISION
        finally:
            await engine.dispose()

    asyncio.run(scenario())


def test_unknown_partial_schema_is_rejected_without_stamping_or_recreating(tmp_path):
    async def scenario():
        engine, _ = _database(tmp_path, "unknown.db")
        try:
            async with engine.begin() as connection:
                await connection.execute(text("CREATE TABLE unrelated (id INTEGER PRIMARY KEY)"))
            with pytest.raises(RuntimeError, match="refusing automatic adoption"):
                await run_database_migrations(engine)
            async with engine.connect() as connection:
                tables = set(await connection.run_sync(lambda sync: inspect(sync).get_table_names()))
            assert tables == {"unrelated"}
        finally:
            await engine.dispose()

    asyncio.run(scenario())


def test_downgrade_refuses_to_drop_application_data(tmp_path):
    async def scenario():
        engine, factory = _database(tmp_path, "no-data-loss-downgrade.db")
        try:
            await run_database_migrations(engine)
            async with factory() as session:
                user = User(email="preserve@example.com", password_hash="hash", display_name="Preserve")
                session.add(user)
                await session.commit()
                user_id = user.id
            config = migration_config(engine.url.render_as_string(hide_password=False))
            with pytest.raises(RuntimeError, match="disabled"):
                await asyncio.to_thread(command.downgrade, config, BASELINE_REVISION)
            async with factory() as session:
                assert (await session.get(User, user_id)).email == "preserve@example.com"
            assert await _revision(engine) == HEAD_REVISION
        finally:
            await engine.dispose()

    asyncio.run(scenario())
