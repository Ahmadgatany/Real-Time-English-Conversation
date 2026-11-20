import asyncio
import json
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.db.models import Base, Conversation, User
from app.services import benchmark_exports


def _turn(value: int) -> dict:
    return {
        "end_of_speech_to_first_text_ms": value,
        "frontend_playback_complete_ms": value + 100,
        "backend_audio_chunk_intervals_ms": [12, 15],
    }


def _payload(conversation_id: str, capture_id: str, export_id: str, turn_id: str, value: int) -> dict:
    timestamp = "2026-11-15T12:30:00.000Z"
    return {
        "conversation_id": conversation_id,
        "capture_id": capture_id,
        "export_id": export_id,
        "generated_at": timestamp,
        "turn_id": turn_id,
        "turn_timestamp": timestamp,
        "metadata": {
            "session_id": conversation_id,
            "capture_id": capture_id,
            "export_id": export_id,
            "transport_mode": "buffered",
            "provider": "gemini",
            "test_datetime": timestamp,
        },
        "turn": _turn(value),
    }


async def _database(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'benchmarks.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    conversation_id = str(uuid4())
    async with factory() as session:
        user = User(email=f"{uuid4()}@example.test", password_hash="x", display_name="Bench tester")
        session.add(user)
        await session.flush()
        session.add(Conversation(id=conversation_id, user_id=user.id, topic="Test", mode="general"))
        await session.commit()
    return engine, factory, conversation_id


def test_persists_cumulative_document_and_resumes_after_database_restart(tmp_path):
    async def scenario():
        engine, factory, conversation_id = await _database(tmp_path)
        capture_id, export_id = str(uuid4()), str(uuid4())
        first = _payload(conversation_id, capture_id, export_id, str(uuid4()), 300)
        second = _payload(conversation_id, capture_id, export_id, str(uuid4()), 400)
        async with factory() as session:
            await benchmark_exports.append_turn(conversation_id, first, session)
        async with factory() as session:
            cumulative = await benchmark_exports.append_turn(conversation_id, second, session)
        await engine.dispose()

        restarted_engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'benchmarks.db'}")
        restarted_factory = async_sessionmaker(restarted_engine, expire_on_commit=False)
        async with restarted_factory() as session:
            recovered = await benchmark_exports.get_document(conversation_id, session)
        await restarted_engine.dispose()

        assert recovered == cumulative
        assert recovered["conversation_id"] == conversation_id
        assert recovered["metadata"]["capture_id"] == capture_id
        assert recovered["metadata"]["export_id"] == export_id
        assert recovered["generated_at"] == first["generated_at"]
        assert recovered["metadata"]["transport_mode"] == "buffered"
        assert recovered["completed_turns"] == [_turn(300), _turn(400)]
        assert len(recovered["turn_ids"]) == 2

    asyncio.run(scenario())


def test_duplicate_turn_is_idempotent_and_conflicting_retry_is_rejected(tmp_path):
    async def scenario():
        engine, factory, conversation_id = await _database(tmp_path)
        turn_id = str(uuid4())
        payload = _payload(conversation_id, str(uuid4()), str(uuid4()), turn_id, 300)
        async with factory() as session:
            first = await benchmark_exports.append_turn(conversation_id, payload, session)
        async with factory() as session:
            duplicate = await benchmark_exports.append_turn(conversation_id, payload, session)
        assert duplicate == first
        assert len(duplicate["completed_turns"]) == 1

        changed = {**payload, "turn": _turn(999)}
        with pytest.raises(HTTPException) as error:
            async with factory() as session:
                await benchmark_exports.append_turn(conversation_id, changed, session)
        assert error.value.status_code == 409
        await engine.dispose()

    asyncio.run(scenario())


def test_resuming_appends_without_changing_original_ids(tmp_path):
    async def scenario():
        engine, factory, conversation_id = await _database(tmp_path)
        capture_id, export_id = str(uuid4()), str(uuid4())
        async with factory() as session:
            await benchmark_exports.append_turn(conversation_id, _payload(conversation_id, capture_id, export_id, str(uuid4()), 250), session)
        async with factory() as session:
            recovered = await benchmark_exports.get_document(conversation_id, session)
        resume_turn = _payload(conversation_id, recovered["metadata"]["capture_id"], recovered["metadata"]["export_id"], str(uuid4()), 500)
        async with factory() as session:
            continued = await benchmark_exports.append_turn(conversation_id, resume_turn, session)
        assert continued["metadata"]["capture_id"] == capture_id
        assert continued["metadata"]["export_id"] == export_id
        assert [turn["frontend_playback_complete_ms"] for turn in continued["completed_turns"]] == [350, 600]
        await engine.dispose()

    asyncio.run(scenario())


def test_concurrent_updates_are_not_lost(tmp_path):
    async def scenario():
        engine, factory, conversation_id = await _database(tmp_path)
        capture_id, export_id = str(uuid4()), str(uuid4())
        initial = _payload(conversation_id, capture_id, export_id, str(uuid4()), 100)
        async with factory() as session:
            await benchmark_exports.append_turn(conversation_id, initial, session)
        first = _payload(conversation_id, capture_id, export_id, str(uuid4()), 200)
        second = _payload(conversation_id, capture_id, export_id, str(uuid4()), 300)

        async def append(payload):
            async with factory() as session:
                return await benchmark_exports.append_turn(conversation_id, payload, session)

        await asyncio.gather(append(first), append(second))
        async with factory() as session:
            document = await benchmark_exports.get_document(conversation_id, session)
        assert len(document["completed_turns"]) == 3
        assert {turn["end_of_speech_to_first_text_ms"] for turn in document["completed_turns"]} == {100, 200, 300}
        await engine.dispose()

    asyncio.run(scenario())


def test_old_per_turn_export_snapshots_migrate_to_one_cumulative_document(tmp_path, monkeypatch):
    async def scenario():
        engine, factory, conversation_id = await _database(tmp_path)
        legacy_dir = tmp_path / "legacy-runs"
        legacy_dir.mkdir()
        capture_id = str(uuid4())
        for count in (1, 2):
            payload = {
                "schema_version": 2,
                "generated_at": f"2026-11-15T12:3{count}:00Z",
                "metadata": {
                    "session_id": conversation_id,
                    "capture_id": capture_id,
                    "export_id": str(uuid4()),
                    "transport_mode": "buffered",
                },
                "completed_turns": [_turn(100), _turn(200)][:count],
            }
            path = legacy_dir / f"benchmark-{conversation_id}-{count}.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
        monkeypatch.setattr(benchmark_exports, "LEGACY_EXPORTS_DIR", legacy_dir)

        async with factory() as session:
            migrated = await benchmark_exports.get_document(conversation_id, session)
        assert migrated["metadata"]["capture_id"] == capture_id
        assert len(migrated["completed_turns"]) == 2
        append = _payload(conversation_id, capture_id, migrated["metadata"]["export_id"], str(uuid4()), 300)
        async with factory() as session:
            cumulative = await benchmark_exports.append_turn(conversation_id, append, session)
        assert len(cumulative["completed_turns"]) == 3
        await engine.dispose()

    asyncio.run(scenario())
