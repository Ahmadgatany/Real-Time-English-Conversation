import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi import Response
from fastapi import WebSocketDisconnect
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import main
from app.api.conversations import create_conversation, end_conversation
from app.api.schemas import ConversationCreate, EndConversationInput
from app.core.config import Settings
from app.db.database import create_database
from app.db.migrations import run_database_migrations
from app.db.models import Conversation, User
from app.services.realtime import connection as realtime_connection
from app.services.conversation.lifecycle import general_elapsed_seconds
from app.services.realtime.connection import RealtimeConnection
from app.services.sessions.manager import SessionManager


def test_auth_conversation_history_and_profile_flow() -> None:
    email = f"user-{uuid4()}@example.com"
    with TestClient(main.app) as client:
        signup = client.post(
            "/api/auth/signup",
            json={"email": email, "password": "password123", "display_name": "Test User"},
        )
        assert signup.status_code == 201
        assert signup.json()["email"] == email

        me = client.get("/api/auth/me")
        assert me.status_code == 200
        assert me.json()["display_name"] == "Test User"

        profile = client.patch(
            "/api/auth/me",
            json={"voice": "Kore", "speaking_style": "friendly", "auto_start": False},
        )
        assert profile.status_code == 200
        assert profile.json()["preferences"]["auto_start"] is False

        created = client.post("/api/conversations", json={"topic": "Travel"})
        assert created.status_code == 201
        conversation_id = created.json()["id"]

        history = client.get("/api/conversations")
        assert history.status_code == 200
        assert history.json()[0]["id"] == conversation_id

        ended = client.post(
            f"/api/conversations/{conversation_id}/end", json={"duration_seconds": 90}
        )
        assert ended.status_code == 200
        assert 0 <= ended.json()["duration_seconds"] <= 1200
        assert "Travel" in ended.json()["summary"]

        deleted = client.delete(f"/api/conversations/{conversation_id}")
        assert deleted.status_code == 204
        assert client.get(f"/api/conversations/{conversation_id}").status_code == 404

        assert client.post("/api/auth/logout").status_code == 204
        assert client.get("/api/auth/me").status_code == 401


def test_general_session_expiry_is_enforced_on_reconnect_and_persisted() -> None:
    email = f"general-expiry-{uuid4()}@example.com"
    with TestClient(main.app) as client:
        assert client.post("/api/auth/signup", json={
            "email": email, "password": "password123", "display_name": "Timer"
        }).status_code == 201
        created = client.post("/api/conversations", json={"topic": "Travel", "mode": "general"})
        assert created.status_code == 201
        conversation_id = created.json()["id"]

        async def expire_start_time() -> None:
            async with main.session_factory() as session:
                conversation = await session.get(Conversation, conversation_id)
                assert conversation is not None
                conversation.started_at = datetime.now(UTC) - timedelta(seconds=1300)
                await session.commit()

        asyncio.run(expire_start_time())
        assert client.get("/api/conversations/active-general").json() is None
        path = f"/ws/conversation?conversation_id={conversation_id}&mode=general"
        try:
            with client.websocket_connect(path):
                raise AssertionError("Expired General Conversation accepted a reconnect")
        except WebSocketDisconnect as disconnect:
            assert disconnect.code == 4412

        saved = client.get(f"/api/conversations/{conversation_id}").json()
        assert saved["ended_at"] is not None
        assert saved["duration_seconds"] == 1200
        assert saved["summary"]


def test_general_elapsed_duration_boundary_is_capped_at_twenty_minutes() -> None:
    start = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
    conversation = Conversation(
        id=str(uuid4()), user_id=str(uuid4()), topic="Timer", mode="general", started_at=start
    )
    assert general_elapsed_seconds(conversation, start + timedelta(seconds=1199)) == 1199
    assert general_elapsed_seconds(conversation, start + timedelta(seconds=1200)) == 1200
    assert general_elapsed_seconds(conversation, start + timedelta(seconds=1400)) == 1200


def test_general_realtime_rejects_audio_and_processing_at_the_limit() -> None:
    class Socket:
        def __init__(self) -> None:
            self.sent: list[dict] = []
            self.close_code: int | None = None

        async def send_json(self, message: dict) -> None:
            self.sent.append(message)

        async def close(self, code: int) -> None:
            self.close_code = code

    socket = Socket()
    conversation = Conversation(
        id=str(uuid4()),
        user_id=str(uuid4()),
        topic="Timer",
        mode="general",
        started_at=datetime.now(UTC) - timedelta(seconds=1200),
    )
    connection = RealtimeConnection(
        socket, SessionManager(), main.ai_provider, mode="general", persistent_conversation=conversation
    )
    connection.audio_buffer.extend(b"audio submitted at the limit")

    async def exercise() -> None:
        await connection._handle_event({"type": "audio_start"})
        await connection._process_utterance()

    asyncio.run(exercise())
    assert connection.general_session_expired
    assert connection.audio_buffer == b""
    assert connection.processing_task is None
    assert socket.close_code == 4412
    assert any(event["type"] == "session_ended" for event in socket.sent)


def test_general_end_persists_actual_capped_duration_not_client_value() -> None:
    email = f"general-duration-{uuid4()}@example.com"
    with TestClient(main.app) as client:
        assert client.post("/api/auth/signup", json={
            "email": email, "password": "password123", "display_name": "Timer"
        }).status_code == 201
        created = client.post("/api/conversations", json={"mode": "general"})
        conversation_id = created.json()["id"]

        async def age_start_time() -> None:
            async with main.session_factory() as session:
                conversation = await session.get(Conversation, conversation_id)
                assert conversation is not None
                conversation.started_at = datetime.now(UTC) - timedelta(seconds=75)
                await session.commit()

        asyncio.run(age_start_time())
        ended = client.post(
            f"/api/conversations/{conversation_id}/end", json={"duration_seconds": 5}
        )
        assert ended.status_code == 200
        assert ended.json()["duration_seconds"] in {74, 75}


def test_general_backend_timer_finalizes_without_a_frontend_end_request(monkeypatch) -> None:
    email = f"general-auto-end-{uuid4()}@example.com"

    class LegacyProvider:
        settings = Settings(realtime_provider="legacy")

    monkeypatch.setattr(main, "ai_provider", LegacyProvider())
    monkeypatch.setattr(main, "general_elapsed_seconds", lambda _conversation: 0)
    monkeypatch.setattr(realtime_connection, "general_remaining_since", lambda _started_at: 0.0)
    with TestClient(main.app) as client:
        assert client.post("/api/auth/signup", json={
            "email": email, "password": "password123", "display_name": "Timer"
        }).status_code == 201
        created = client.post("/api/conversations", json={"mode": "general"})
        conversation_id = created.json()["id"]

        async def age_start_time() -> None:
            async with main.session_factory() as session:
                conversation = await session.get(Conversation, conversation_id)
                assert conversation is not None
                conversation.started_at = datetime.now(UTC) - timedelta(seconds=1300)
                await session.commit()

        asyncio.run(age_start_time())
        path = f"/ws/conversation?conversation_id={conversation_id}&mode=general"
        with client.websocket_connect(path) as websocket:
            assert websocket.receive_json()["type"] == "session_ready"
            assert websocket.receive_json() == {
                "type": "session_ended",
                "reason": "duration_limit",
                "durationSeconds": 1200,
            }
            with pytest.raises(WebSocketDisconnect) as disconnect:
                websocket.receive_json()
            assert disconnect.value.code == 4412

        saved = client.get(f"/api/conversations/{conversation_id}").json()
        assert saved["ended_at"] is not None
        assert saved["duration_seconds"] == 1200


def test_protected_routes_reject_anonymous_requests() -> None:
    with TestClient(main.app) as client:
        assert client.get("/api/conversations").status_code == 401
        assert client.post("/api/conversations", json={"topic": "Travel"}).status_code == 401


def test_ielts_setup_validation_and_configuration_persistence() -> None:
    email = f"ielts-{uuid4()}@example.com"
    with TestClient(main.app) as client:
        assert client.post("/api/auth/signup", json={
            "email": email, "password": "password123", "display_name": "IELTS User"
        }).status_code == 201
        setup = {"mode": "practice", "parts": [2, 3], "topics": {"2": "memorable_place", "3": "memorable_place"}}
        created = client.post("/api/conversations", json={"topic": "IELTS Part Practice", "mode": "ielts", "exam_config": setup})
        assert created.status_code == 201
        conversation_id = created.json()["id"]
        assert created.json()["exam_config"] == setup
        assert client.get(f"/api/conversations/{conversation_id}").json()["exam_config"] == setup
        duplicate = client.post("/api/conversations", json={"topic": "IELTS Part Practice", "mode": "ielts", "exam_config": setup})
        assert duplicate.status_code == 200
        assert duplicate.json()["id"] == conversation_id
        assert client.get("/api/conversations/active-ielts").json()["id"] == conversation_id
        assert client.delete(f"/api/conversations/{conversation_id}").status_code == 409
        different_setup = client.post("/api/conversations", json={"mode": "ielts", "exam_config": {
            "mode": "practice", "parts": [1], "topics": {"1": "home"}
        }})
        assert different_setup.status_code == 409

        invalid = client.post("/api/conversations", json={"mode": "ielts", "exam_config": {
            "mode": "practice", "parts": [1, 1], "topics": {}
        }})
        assert invalid.status_code == 422

        full_mock_parts = client.post("/api/conversations", json={"mode": "ielts", "exam_config": {
            "mode": "full_mock", "parts": [1], "topics": {}
        }})
        assert full_mock_parts.status_code == 422
        reordered_full_mock = client.post("/api/conversations", json={"mode": "ielts", "exam_config": {
            "mode": "full_mock", "parts": [3, 2, 1], "topics": {}
        }})
        assert reordered_full_mock.status_code == 422


def test_ielts_early_end_is_not_evaluable_as_a_completed_mock() -> None:
    email = f"ielts-incomplete-{uuid4()}@example.com"
    with TestClient(main.app) as client:
        assert client.post("/api/auth/signup", json={
            "email": email, "password": "password123", "display_name": "IELTS User"
        }).status_code == 201
        created = client.post("/api/conversations", json={
            "topic": "IELTS Full Mock",
            "mode": "ielts",
            "exam_config": {"mode": "full_mock", "parts": [1, 2, 3], "topics": {}},
        })
        assert created.status_code == 201
        conversation_id = created.json()["id"]
        ended = client.post(
            f"/api/conversations/{conversation_id}/end", json={"duration_seconds": 20}
        )
        assert ended.status_code == 200
        assert ended.json()["feedback"]["completed"] is False
        assert "ended early" in ended.json()["summary"]
        original_end = ended.json()["ended_at"]
        repeated_end = client.post(
            f"/api/conversations/{conversation_id}/end", json={"duration_seconds": 80}
        )
        assert repeated_end.status_code == 200
        assert repeated_end.json()["ended_at"] == original_end
        assert repeated_end.json()["duration_seconds"] == 20
        assert client.get("/api/conversations/active-ielts").json() is None
        assert client.get(f"/api/conversations/{conversation_id}/evaluation").status_code == 409


def test_active_ielts_lookup_is_owned_by_the_signed_in_user() -> None:
    with TestClient(main.app) as client:
        first_email = f"ielts-owner-{uuid4()}@example.com"
        assert client.post("/api/auth/signup", json={
            "email": first_email, "password": "password123", "display_name": "First"
        }).status_code == 201
        created = client.post("/api/conversations", json={"mode": "ielts"})
        assert created.status_code == 201
        conversation_id = created.json()["id"]
        assert client.post("/api/auth/logout").status_code == 204

        second_email = f"ielts-owner-{uuid4()}@example.com"
        assert client.post("/api/auth/signup", json={
            "email": second_email, "password": "password123", "display_name": "Second"
        }).status_code == 201
        assert client.get("/api/conversations/active-ielts").json() is None
        assert client.get(f"/api/conversations/{conversation_id}").status_code == 404


def test_completed_ielts_session_is_not_active_and_end_is_idempotent() -> None:
    email = f"ielts-completed-{uuid4()}@example.com"
    with TestClient(main.app) as client:
        assert client.post("/api/auth/signup", json={
            "email": email, "password": "password123", "display_name": "IELTS User"
        }).status_code == 201
        created = client.post("/api/conversations", json={"mode": "ielts"})
        conversation_id = created.json()["id"]

        async def mark_completed():
            async with main.session_factory() as session:
                conversation = await session.scalar(
                    select(Conversation).where(Conversation.id == conversation_id)
                )
                conversation.ended_at = datetime.now(UTC)
                conversation.feedback = {"completed": True, "exam": {"state": "FINISHED"}}
                conversation.exam_state = {"state": "FINISHED"}
                await session.commit()

        asyncio.run(mark_completed())
        assert client.get("/api/conversations/active-ielts").json() is None
        first_end = client.post(
            f"/api/conversations/{conversation_id}/end", json={"duration_seconds": 25}
        ).json()
        second_end = client.post(
            f"/api/conversations/{conversation_id}/end", json={"duration_seconds": 80}
        ).json()
        assert first_end["duration_seconds"] == 25
        assert second_end["duration_seconds"] == 25
        assert second_end["ended_at"] == first_end["ended_at"]


def test_concurrent_identical_ielts_creations_share_one_session(tmp_path) -> None:
    async def scenario():
        engine, factory = create_database(
            Settings(database_url=f"sqlite+aiosqlite:///{tmp_path / 'concurrent-ielts.db'}")
        )
        await run_database_migrations(engine)
        async with factory() as session:
            user = User(email="concurrent-ielts@example.com", password_hash="hash", display_name="User")
            session.add(user)
            await session.commit()

        payload = ConversationCreate(mode="ielts")

        async def create(response):
            async with factory() as session:
                return await create_conversation(payload, response, user, session)

        first_response, second_response = Response(), Response()
        first_response.status_code = 201
        second_response.status_code = 201
        first, second = await asyncio.gather(create(first_response), create(second_response))
        assert first.id == second.id
        assert sorted([first_response.status_code, second_response.status_code]) == [200, 201]
        async with factory() as session:
            conversations = (await session.scalars(select(Conversation))).all()
            assert len(conversations) == 1
        async def end(duration):
            async with factory() as session:
                return await end_conversation(
                    first.id, EndConversationInput(duration_seconds=duration), user, session
                )

        ended_first, ended_second = await asyncio.gather(end(20), end(80))
        assert ended_first.ended_at == ended_second.ended_at
        assert ended_first.duration_seconds == ended_second.duration_seconds
        assert ended_first.feedback["completed"] is False
        await engine.dispose()

    asyncio.run(scenario())
