import asyncio
import time
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import selectinload
from starlette.websockets import WebSocketDisconnect

from app import main
from app.core.config import Settings
from app.db.database import create_database
from app.db.migrations import run_database_migrations
from app.db.models import Conversation, User
from app.services.ielts.engine import IELTSState
from app.services.realtime.connection import RealtimeConnection
from app.services.sessions.manager import SessionManager


class FakeWebSocket:
    def __init__(self):
        self.events = []
        self.audio = []

    async def send_json(self, event):
        self.events.append(event)

    async def send_bytes(self, audio):
        self.audio.append(audio)


class FailingPromptWebSocket(FakeWebSocket):
    async def accept(self):
        pass

    async def send_json(self, event):
        if event.get("type") == "assistant_text":
            raise RuntimeError("socket closed during examiner prompt")
        await super().send_json(event)


class DisconnectingAudioWebSocket(FakeWebSocket):
    async def send_bytes(self, _audio):
        raise WebSocketDisconnect(code=1000)


async def acknowledge_last_prompt(connection, websocket):
    prompt = next(event for event in reversed(websocket.events) if event.get("type") == "voice_mode")
    await connection._handle_event({"type": "exam_prompt_played", "promptId": prompt["promptId"]})


class FakeProvider:
    def __init__(self):
        self.settings = Settings(ielts_tts_mode="legacy")


class FailingTTSProvider(FakeProvider):
    async def synthesize(self, text):
        raise RuntimeError("tts unavailable")
        yield b""


class SuccessfulTTSProvider(FakeProvider):
    async def synthesize(self, text):
        yield text.encode("utf-8")


class StreamingSettingsProvider(FakeProvider):
    def __init__(self):
        self.settings = Settings(ielts_tts_mode="streaming")


class FakeIELTSStreamTTS:
    def __init__(self, chunks=(b"\x01\x00", b"\x02\x00"), fail_after=None):
        self.chunks = chunks
        self.fail_after = fail_after
        self.texts = []

    async def stream(self, text):
        self.texts.append(text)
        for index, chunk in enumerate(self.chunks):
            if self.fail_after is not None and index == self.fail_after:
                raise RuntimeError("stream interrupted")
            yield chunk


class FailingSession:
    def __init__(self, conversation):
        self.conversation = conversation

    async def get(self, model, conversation_id):
        return self.conversation

    def add(self, value):
        pass

    async def commit(self):
        raise RuntimeError("database unavailable")


class FailingSessionFactory:
    def __init__(self, conversation):
        self.conversation = conversation

    def __call__(self):
        return self

    async def __aenter__(self):
        return FailingSession(self.conversation)

    async def __aexit__(self, *_):
        return False


def test_accepted_ielts_answer_and_state_persist_together_and_stale_answer_is_ignored(tmp_path):
    async def scenario():
        settings = Settings(database_url=f"sqlite+aiosqlite:///{tmp_path / 'ielts-state.db'}")
        engine, factory = create_database(settings)
        await run_database_migrations(engine)
        async with factory() as session:
            user = User(email="ielts-state@example.com", password_hash="hash", display_name="IELTS")
            session.add(user)
            await session.flush()
            conversation = Conversation(
                user_id=user.id,
                topic="IELTS Practice",
                mode="ielts",
                exam_config={"mode": "practice", "parts": [1], "topics": {"1": "home"}},
            )
            session.add(conversation)
            await session.commit()
            await session.refresh(conversation)

        websocket = FakeWebSocket()
        connection = RealtimeConnection(
            websocket,
            SessionManager(),
            FakeProvider(),
            mode="ielts",
            voice_mode="browser",
            persistent_conversation=conversation,
            session_factory=factory,
        )
        connection.ielts_exam.start(10)
        await connection._handle_ielts_transcript("My name is Sara", IELTSState.INTRO)
        await connection._handle_ielts_transcript("I come from Alexandria", IELTSState.INTRO)
        before_stale = connection.ielts_exam.serialize()
        await connection._handle_ielts_transcript("A delayed introduction answer", IELTSState.INTRO)
        assert connection.ielts_exam.serialize() == before_stale
        assert any(event.get("type") == "exam_wait" for event in websocket.events)

        async with factory() as session:
            saved = await session.scalar(
                select(Conversation)
                .where(Conversation.id == conversation.id)
                .options(selectinload(Conversation.messages))
            )
            assert saved is not None
            assert saved.exam_state["state"] == "PART_1"
            assert saved.exam_state["intro_index"] == 2
            assert len(saved.exam_state["answers"]) == 2
            user_messages = [message for message in saved.messages if message.role == "user"]
            assert [message.text for message in user_messages] == ["My name is Sara", "I come from Alexandria"]
            assert len({message.sequence for message in saved.messages}) == len(saved.messages)

            resumed = RealtimeConnection(
                FakeWebSocket(), SessionManager(), FakeProvider(), mode="ielts",
                persistent_conversation=saved, session_factory=factory,
            )
            assert resumed.ielts_exam.state == IELTSState.PART_1
            assert resumed.ielts_exam.part1_index == 0
            assert resumed.ielts_exam.intro_index == 2
        await engine.dispose()

    asyncio.run(scenario())


def test_part_two_reconnect_starts_preparation_and_timer_completion_announces_once():
    async def scenario():
        websocket = FakeWebSocket()
        practice_conversation = Conversation(
            user_id="practice-user",
            topic="Part 2 practice",
            mode="ielts",
            exam_config={"mode": "practice", "parts": [2], "topics": {"2": "learn_skill"}},
        )
        connection = RealtimeConnection(
            websocket, SessionManager(), FakeProvider(), mode="ielts", voice_mode="browser",
            persistent_conversation=practice_conversation,
        )
        exam = connection.ielts_exam
        exam.start(0)
        exam.handle_candidate("Name", 1)
        cue = exam.handle_candidate("Place", 2)
        assert cue.state == IELTSState.PART_2

        await connection._resume_ielts_exam()
        assert exam.state == IELTSState.PART_2
        await acknowledge_last_prompt(connection, websocket)
        assert exam.state == IELTSState.PREPARATION
        assert exam.deadline_at is not None
        prep_event = [event for event in websocket.events if event.get("type") == "exam_state"][-1]
        assert prep_event["cueCard"]["id"] == "learn_skill"
        assert prep_event["remainingSeconds"] in range(59, 61)

        exam.state = IELTSState.LONG_TURN
        exam.deadline_at = 1
        await connection._run_exam_timer()
        await acknowledge_last_prompt(connection, websocket)
        completions = [event for event in websocket.events if event.get("type") == "exam_finished"]
        assert len(completions) == 1
        assert exam.state == IELTSState.FINISHED

    asyncio.run(scenario())


def test_part_two_reconnect_catches_up_expired_preparation_and_keeps_cue_card_visible():
    async def scenario():
        websocket = FakeWebSocket()
        conversation = Conversation(
            user_id="practice-user", topic="Part 2 practice", mode="ielts",
            exam_config={"mode": "practice", "parts": [2], "topics": {"2": "learn_skill"}},
        )
        connection = RealtimeConnection(
            websocket, SessionManager(), FakeProvider(), mode="ielts", voice_mode="browser",
            persistent_conversation=conversation,
        )
        exam = connection.ielts_exam
        exam.state = IELTSState.PREPARATION
        exam.deadline_at = time.time() - 30
        exam.phase_started_at = exam.deadline_at - 60

        await connection._resume_ielts_exam()

        assert exam.state == IELTSState.LONG_TURN
        assert exam.deadline_at > time.time()
        state_event = next(event for event in websocket.events if event.get("type") == "exam_state")
        assert state_event["state"] == "LONG_TURN"
        assert state_event["cueCard"]["id"] == "learn_skill"
        assistant_prompts = [event["text"] for event in websocket.events if event.get("type") == "assistant_text"]
        assert len(assistant_prompts) == 1
        assert "speaking time is underway" in assistant_prompts[0]
        assert "here is your task card" not in assistant_prompts[0].lower()

    asyncio.run(scenario())


def test_part_two_reconnect_after_full_mock_speaking_deadline_resumes_part_three():
    async def scenario():
        websocket = FakeWebSocket()
        conversation = Conversation(
            user_id="mock-user", topic="IELTS Full Mock", mode="ielts",
            exam_config={"mode": "full_mock", "parts": [1, 2, 3], "topics": {"2": "learn_skill"}},
        )
        connection = RealtimeConnection(
            websocket, SessionManager(), FakeProvider(), mode="ielts", voice_mode="browser",
            persistent_conversation=conversation,
        )
        exam = connection.ielts_exam
        exam.state = IELTSState.LONG_TURN
        exam.active_part_index = 1
        exam.deadline_at = time.time() - 1
        exam.phase_started_at = exam.deadline_at - 120

        await connection._resume_ielts_exam()

        assert exam.state == IELTSState.PART_3
        states = [event["state"] for event in websocket.events if event.get("type") == "exam_state"]
        assert states == ["PART_3"]
        prompts = [event["text"] for event in websocket.events if event.get("type") == "assistant_text"]
        assert len(prompts) == 1
        assert prompts[0] in exam.selected_part3
        assert not any(event.get("type") == "exam_finished" for event in websocket.events)

    asyncio.run(scenario())


def test_repeated_part_two_finish_and_late_audio_cannot_advance_twice():
    async def scenario():
        websocket = FakeWebSocket()
        connection = RealtimeConnection(
            websocket, SessionManager(), FakeProvider(), mode="ielts", voice_mode="browser"
        )
        exam = connection.ielts_exam
        exam.state = IELTSState.LONG_TURN
        exam.active_part_index = 1
        exam.deadline_at = time.time() + 120
        stale_position = exam.input_position()

        await connection._handle_event({"type": "exam_finish"})
        state_after_finish = exam.serialize()
        await connection._handle_event({"type": "exam_finish"})
        await connection._handle_ielts_transcript("late long-turn audio", stale_position)

        assert exam.state == IELTSState.PART_3
        assert exam.serialize() == state_after_finish
        prompts = [event["text"] for event in websocket.events if event.get("type") == "assistant_text"]
        assert len(prompts) == 1
        assert "more general questions" in prompts[0]

    asyncio.run(scenario())


def test_part_two_only_practice_deadline_completion_is_announced_once():
    async def scenario():
        websocket = FakeWebSocket()
        conversation = Conversation(
            user_id="practice-user", topic="Part 2 practice", mode="ielts",
            exam_config={"mode": "practice", "parts": [2], "topics": {"2": "learn_skill"}},
        )
        connection = RealtimeConnection(
            websocket, SessionManager(), FakeProvider(), mode="ielts", voice_mode="browser",
            persistent_conversation=conversation,
        )
        exam = connection.ielts_exam
        exam.state = IELTSState.LONG_TURN
        exam.deadline_at = time.time() - 1
        await connection._resume_ielts_exam()

        assert exam.state == IELTSState.FINISHED
        await acknowledge_last_prompt(connection, websocket)
        assert len([event for event in websocket.events if event.get("type") == "exam_finished"]) == 1
        assert not any("overall band" in event.get("text", "").lower() for event in websocket.events)

    asyncio.run(scenario())


def test_part_three_reconnect_resumes_next_saved_question_without_replaying_answer():
    async def scenario():
        conversation = Conversation(
            user_id="practice-user", topic="Part 3 practice", mode="ielts",
            exam_config={"mode": "practice", "parts": [3], "topics": {"3": "learn_skill"}},
        )
        first_socket = FakeWebSocket()
        first = RealtimeConnection(
            first_socket, SessionManager(), FakeProvider(), mode="ielts", voice_mode="browser",
            persistent_conversation=conversation,
        )
        exam = first.ielts_exam
        exam.start(1)
        exam.handle_candidate("Sam", 2)
        intro = exam.handle_candidate("Cairo", 3)
        assert intro.state == IELTSState.PART_3
        previous_position = exam.input_position()
        answered_question = exam.selected_part3[exam.part3_index]
        await first._handle_ielts_transcript("Adults should keep learning", previous_position)
        conversation.exam_state = exam.serialize()
        selected_ids = list(exam.selected_part3_ids)

        resumed_socket = FakeWebSocket()
        resumed = RealtimeConnection(
            resumed_socket, SessionManager(), FakeProvider(), mode="ielts", voice_mode="browser",
            persistent_conversation=conversation,
        )
        assert resumed.ielts_exam.selected_part3_ids == selected_ids
        assert resumed.ielts_exam.answers[-1]["text"] == "Adults should keep learning"
        await resumed._resume_ielts_exam()

        event = next(event for event in resumed_socket.events if event.get("type") == "exam_state")
        next_question = resumed.ielts_exam.selected_part3[1]
        assert event["questionPosition"] == 2
        assert event["questionCount"] == resumed.ielts_exam.config.part3_questions
        assert next(event["text"] for event in resumed_socket.events if event.get("type") == "assistant_text") == next_question
        assert answered_question != next_question
        state_before_stale = resumed.ielts_exam.serialize()
        await resumed._handle_ielts_transcript("Duplicate old response", previous_position)
        assert resumed.ielts_exam.serialize() == state_before_stale

    asyncio.run(scenario())


def test_candidate_audio_is_rejected_until_the_current_prompt_playback_is_acknowledged():
    async def scenario():
        websocket = FakeWebSocket()
        conversation = Conversation(
            user_id="practice-user", topic="Part 3 practice", mode="ielts",
            exam_config={"mode": "practice", "parts": [3], "topics": {"3": "learn_skill"}},
        )
        connection = RealtimeConnection(
            websocket, SessionManager(), FakeProvider(), mode="ielts", voice_mode="browser",
            persistent_conversation=conversation,
        )
        exam = connection.ielts_exam
        exam.start(1)
        exam.handle_candidate("Sam", 2)
        exam.handle_candidate("Cairo", 3)
        await connection._resume_ielts_exam()
        prompt = next(event for event in websocket.events if event.get("type") == "voice_mode")
        before = exam.serialize()

        await connection._handle_event({"type": "audio_start"})
        assert connection.recording_exam_position is None
        assert exam.serialize() == before
        await connection._handle_event({"type": "exam_prompt_played", "promptId": "from-an-old-socket"})
        assert connection.active_exam_prompt_id == prompt["promptId"]
        await connection._handle_event({"type": "exam_prompt_played", "promptId": prompt["promptId"]})
        position = exam.input_position()
        await connection._handle_event({"type": "audio_start"})
        assert connection.recording_exam_position == position
        await connection._handle_event({"type": "exam_prompt_played", "promptId": prompt["promptId"]})
        assert exam.serialize() == before

    asyncio.run(scenario())


def test_candidate_audio_is_rejected_during_part_two_preparation():
    async def scenario():
        websocket = FakeWebSocket()
        connection = RealtimeConnection(
            websocket, SessionManager(), FakeProvider(), mode="ielts", voice_mode="browser",
        )
        exam = connection.ielts_exam
        exam.state = IELTSState.PREPARATION
        exam.deadline_at = time.time() + 30
        before = exam.serialize()
        await connection._handle_event({"type": "audio_start"})
        assert connection.recording_exam_position is None
        assert exam.serialize() == before
        assert websocket.events[-1]["type"] == "exam_wait"

    asyncio.run(scenario())


def test_tts_failure_keeps_visible_prompt_and_releases_candidate_with_fallback():
    async def scenario():
        websocket = FakeWebSocket()
        connection = RealtimeConnection(
            websocket, SessionManager(), FailingTTSProvider(), mode="ielts", voice_mode="gemini",
        )
        await connection._start_ielts_exam()
        events = websocket.events
        text = next(event["text"] for event in events if event.get("type") == "assistant_text")
        fallback = next(event for event in events if event.get("type") == "exam_prompt_fallback")
        assert text == connection.ielts_exam.INTRO_PROMPTS[0]
        assert any(event.get("type") == "voice_error" for event in events)
        assert connection.active_exam_prompt_id == fallback["promptId"]
        await connection._handle_event({"type": "exam_prompt_played", "promptId": fallback["promptId"]})
        assert connection.active_exam_prompt_id is None
        assert events[-1]["type"] == "ready"

    asyncio.run(scenario())


def test_tts_audio_uses_the_exact_prompt_text_and_waits_for_playback_ack():
    async def scenario():
        websocket = FakeWebSocket()
        connection = RealtimeConnection(
            websocket, SessionManager(), SuccessfulTTSProvider(), mode="ielts", voice_mode="gemini",
        )
        await connection._start_ielts_exam()
        prompt = next(event for event in websocket.events if event.get("type") == "assistant_text")
        audio_start = next(event for event in websocket.events if event.get("type") == "audio_start")
        audio_end = next(event for event in websocket.events if event.get("type") == "audio_end")
        assert audio_start["promptId"] == prompt["promptId"]
        assert audio_end["promptId"] == prompt["promptId"]
        assert websocket.audio == [prompt["text"].encode("utf-8")]
        assert not any(event.get("type") == "ready" for event in websocket.events)
        assert connection.active_exam_prompt_id == prompt["promptId"]
        await connection._handle_event({"type": "exam_prompt_played", "promptId": prompt["promptId"]})
        assert websocket.events[-1]["type"] == "ready"
        assert connection.active_exam_prompt_id is None

    asyncio.run(scenario())


def test_ielts_stream_sends_pcm_deltas_in_order_and_correlates_playback_ack():
    async def scenario():
        websocket = FakeWebSocket()
        connection = RealtimeConnection(websocket, SessionManager(), StreamingSettingsProvider(), mode="ielts")
        stream = FakeIELTSStreamTTS()
        connection.ielts_tts = stream
        await connection._start_ielts_exam()
        prompt = next(e for e in websocket.events if e.get("type") == "assistant_text")
        start = next(e for e in websocket.events if e.get("type") == "audio_start")
        chunks = [e for e in websocket.events if e.get("type") == "audio_chunk"]
        end = next(e for e in websocket.events if e.get("type") == "audio_end")
        assert stream.texts == [prompt["text"]]
        assert start["promptId"] == end["promptId"] == prompt["promptId"]
        assert start["mimeType"] == "audio/pcm;rate=24000"
        assert start["pcmFormat"] == "s16le" and start["channels"] == 1
        assert [chunk["sequence"] for chunk in chunks] == [0, 1]
        assert [event for event in websocket.events if event.get("type") == "audio_chunk"][0]["streamId"] == end["streamId"]
        assert websocket.audio == [b"\x01\x00", b"\x02\x00"]
        assert not any(event.get("type") == "ready" for event in websocket.events)
        report = next(e for e in websocket.events if e.get("type") == "latency_metrics")
        assert report["endOfSpeechToFirstAudioMs"] is not None
        assert report["audioGenerationCompleteMs"] >= report["endOfSpeechToFirstAudioMs"]
        await connection._handle_event({"type": "exam_prompt_played", "promptId": "stale"})
        assert connection.active_exam_prompt_id == prompt["promptId"]
        await connection._handle_event({"type": "exam_prompt_played", "promptId": prompt["promptId"]})
        assert websocket.events[-1]["type"] == "ready"
        ready_count = sum(event.get("type") == "ready" for event in websocket.events)
        state_count = sum(event.get("type") == "exam_state" for event in websocket.events)
        await connection._handle_event({"type": "exam_prompt_played", "promptId": prompt["promptId"]})
        assert sum(event.get("type") == "ready" for event in websocket.events) == ready_count
        assert sum(event.get("type") == "exam_state" for event in websocket.events) == state_count

    asyncio.run(scenario())


def test_ielts_audio_end_precedes_slow_usage_persistence_and_ack_remains_live():
    async def scenario():
        websocket = FakeWebSocket()
        connection = RealtimeConnection(websocket, SessionManager(), StreamingSettingsProvider(), mode="ielts")
        connection.ielts_tts = FakeIELTSStreamTTS()
        usage_started = asyncio.Event()
        finish_usage = asyncio.Event()

        async def slow_usage(*_args, **_kwargs):
            usage_started.set()
            await finish_usage.wait()

        connection._persist_usage = slow_usage
        sending = asyncio.create_task(connection._start_ielts_exam())
        await asyncio.wait_for(usage_started.wait(), timeout=2)
        prompt = next(event for event in websocket.events if event.get("type") == "assistant_text")
        end = next(event for event in websocket.events if event.get("type") == "audio_end")
        assert end["promptId"] == prompt["promptId"]
        assert sending.done()

        await connection._handle_event({"type": "exam_prompt_played", "promptId": prompt["promptId"]})
        assert connection.active_exam_prompt_id is None
        assert websocket.events[-1]["type"] == "ready"

        finish_usage.set()
        await sending
        await asyncio.gather(*tuple(connection.ielts_tts_usage_tasks))

    asyncio.run(scenario())


def test_ielts_usage_persistence_failure_does_not_interrupt_completed_audio():
    async def scenario():
        websocket = FakeWebSocket()
        connection = RealtimeConnection(websocket, SessionManager(), StreamingSettingsProvider(), mode="ielts")
        connection.ielts_tts = FakeIELTSStreamTTS()

        async def failed_usage(*_args, **_kwargs):
            raise RuntimeError("database unavailable")

        connection._persist_usage = failed_usage
        await connection._start_ielts_exam()
        await asyncio.gather(*tuple(connection.ielts_tts_usage_tasks))
        prompt = next(event for event in websocket.events if event.get("type") == "assistant_text")
        end = next(event for event in websocket.events if event.get("type") == "audio_end")
        assert end["promptId"] == prompt["promptId"]
        assert end.get("interrupted") is not True
        assert not any(event.get("type") == "exam_prompt_audio_error" for event in websocket.events)
        assert connection.active_exam_prompt_id == prompt["promptId"]

    asyncio.run(scenario())


def test_ielts_stream_disconnect_does_not_acknowledge_prompt_or_emit_success():
    async def scenario():
        websocket = DisconnectingAudioWebSocket()
        connection = RealtimeConnection(websocket, SessionManager(), StreamingSettingsProvider(), mode="ielts")
        connection.ielts_tts = FakeIELTSStreamTTS()
        with pytest.raises(WebSocketDisconnect):
            await connection._start_ielts_exam()
        assert connection.active_exam_prompt_id is not None
        assert not any(event.get("type") == "exam_prompt_audio_error" for event in websocket.events)
        assert not any(event.get("type") == "ready" for event in websocket.events)

    asyncio.run(scenario())


def test_ielts_stream_failure_does_not_mark_prompt_played_and_retry_reuses_prompt_id():
    async def scenario():
        websocket = FakeWebSocket()
        connection = RealtimeConnection(websocket, SessionManager(), StreamingSettingsProvider(), mode="ielts")
        connection.ielts_tts = FakeIELTSStreamTTS(fail_after=1)
        await connection._start_ielts_exam()
        prompt = next(e for e in websocket.events if e.get("type") == "assistant_text")
        failure = next(e for e in websocket.events if e.get("type") == "exam_prompt_audio_error")
        assert failure["promptId"] == prompt["promptId"]
        assert connection.active_exam_prompt_id == prompt["promptId"]
        assert not any(e.get("type") == "ready" for e in websocket.events)
        connection.ielts_tts = FakeIELTSStreamTTS()
        await connection._handle_event({"type": "exam_prompt_retry", "promptId": prompt["promptId"]})
        retry_start = [e for e in websocket.events if e.get("type") == "audio_start"][-1]
        assert retry_start["promptId"] == prompt["promptId"]
        before = len(websocket.events)
        await connection._handle_event({"type": "exam_prompt_retry", "promptId": "old-prompt"})
        assert len(websocket.events) == before
        assert connection.active_exam_prompt_id == prompt["promptId"]

    asyncio.run(scenario())


def test_ielts_legacy_tts_rollback_can_be_selected():
    connection = RealtimeConnection(FakeWebSocket(), SessionManager(), SuccessfulTTSProvider(), mode="ielts")
    assert connection.ielts_tts is None


def test_legacy_ielts_retry_reuses_the_active_prompt_id():
    class RetryProvider(FakeProvider):
        def __init__(self):
            super().__init__()
            self.calls = 0

        async def synthesize(self, _text):
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("first attempt failed")
            yield b"retry-audio"

    async def scenario():
        websocket = FakeWebSocket()
        provider = RetryProvider()
        connection = RealtimeConnection(websocket, SessionManager(), provider, mode="ielts")
        await connection._start_ielts_exam()
        initial_prompt = next(event for event in websocket.events if event.get("type") == "assistant_text")
        await connection._handle_event({"type": "exam_prompt_retry", "promptId": initial_prompt["promptId"]})
        retry_text = [event for event in websocket.events if event.get("type") == "assistant_text"][-1]
        retry_start = [event for event in websocket.events if event.get("type") == "audio_start"][-1]
        assert retry_text["promptId"] == retry_start["promptId"] == initial_prompt["promptId"]
        assert websocket.audio == [b"retry-audio"]
        assert connection.active_exam_prompt_id == initial_prompt["promptId"]

    asyncio.run(scenario())


def test_general_conversation_prompt_transport_keeps_its_existing_ready_flow():
    async def scenario():
        websocket = FakeWebSocket()
        connection = RealtimeConnection(
            websocket, SessionManager(), FakeProvider(), mode="general", voice_mode="browser",
        )
        await connection._send_assistant_response("Hello there.", "ready")
        assert [event["type"] for event in websocket.events] == [
            "assistant_text", "voice_mode", "ready",
        ]
        assert all("promptId" not in event for event in websocket.events)

    asyncio.run(scenario())


def test_socket_failure_during_initial_exam_prompt_runs_connection_cleanup():
    async def scenario():
        manager = SessionManager()
        connection = RealtimeConnection(
            FailingPromptWebSocket(), manager, FakeProvider(), mode="ielts", voice_mode="browser",
        )
        await connection.run()
        assert manager._sessions == {}
        assert connection.session is None

    asyncio.run(scenario())


def test_final_part_three_answer_finishes_once_and_ignores_duplicate_audio():
    async def scenario():
        websocket = FakeWebSocket()
        conversation = Conversation(
            user_id="practice-user", topic="Part 3 practice", mode="ielts",
            exam_config={"mode": "practice", "parts": [3], "topics": {"3": "learn_skill"}},
        )
        connection = RealtimeConnection(
            websocket, SessionManager(), FakeProvider(), mode="ielts", voice_mode="browser",
            persistent_conversation=conversation,
        )
        exam = connection.ielts_exam
        exam.start(1)
        exam.handle_candidate("Sam", 2)
        exam.handle_candidate("Cairo", 3)
        for index in range(exam.config.part3_questions - 1):
            await connection._handle_ielts_transcript(
                f"Discussion answer {index}", exam.input_position()
            )
        final_position = exam.input_position()

        await connection._handle_ielts_transcript("My final discussion answer", final_position)
        await acknowledge_last_prompt(connection, websocket)
        completed_state = exam.serialize()
        await connection._handle_ielts_transcript("Duplicate final audio", final_position)

        assert exam.state == IELTSState.FINISHED
        assert exam.serialize() == completed_state
        assert len([event for event in websocket.events if event.get("type") == "exam_finished"]) == 1
        assert exam.answers[-1]["text"] == "My final discussion answer"

    asyncio.run(scenario())


def test_ielts_audio_end_without_matching_audio_start_is_ignored():
    async def scenario():
        websocket = FakeWebSocket()
        connection = RealtimeConnection(
            websocket, SessionManager(), FakeProvider(), mode="ielts"
        )
        before = connection.ielts_exam.serialize()
        await connection._handle_event({"type": "audio_end"})
        assert connection.ielts_exam.serialize() == before
        assert connection.processing_task is None
        assert [event["type"] for event in websocket.events] == ["exam_wait", "ready"]

    asyncio.run(scenario())


def test_failed_answer_commit_rolls_back_in_memory_exam_state():
    async def scenario():
        conversation = Conversation(
            id="unpersisted-conversation",
            user_id="user",
            topic="IELTS",
            mode="ielts",
            exam_config={"mode": "practice", "parts": [1], "topics": {}},
        )
        connection = RealtimeConnection(
            FakeWebSocket(), SessionManager(), FakeProvider(), mode="ielts",
            persistent_conversation=conversation,
            session_factory=FailingSessionFactory(conversation),
        )
        connection.ielts_exam.start(0)
        before = connection.ielts_exam.serialize()
        try:
            await connection._handle_ielts_transcript("Name", IELTSState.INTRO)
        except RuntimeError as error:
            assert str(error) == "database unavailable"
        else:
            raise AssertionError("failed persistence must reject the answer")
        assert connection.ielts_exam.serialize() == before

    asyncio.run(scenario())


def test_old_question_audio_cannot_be_reused_for_next_question():
    async def scenario():
        connection = RealtimeConnection(
            FakeWebSocket(), SessionManager(), FakeProvider(), mode="ielts", voice_mode="browser"
        )
        exam = connection.ielts_exam
        exam.start(0)
        exam.handle_candidate("Name", 1)
        exam.handle_candidate("Place", 2)
        old_question_position = exam.input_position()
        await connection._handle_ielts_transcript("An answer", old_question_position)
        after_accepted_answer = exam.serialize()
        await connection._handle_ielts_transcript("A delayed duplicate", old_question_position)
        assert exam.serialize() == after_accepted_answer

    asyncio.run(scenario())


def test_resume_rejects_state_that_disagrees_with_saved_exam_configuration():
    full_mock = RealtimeConnection(
        FakeWebSocket(), SessionManager(), FakeProvider(), mode="ielts"
    ).ielts_exam
    full_mock.start(0)
    conversation = Conversation(
        id="mismatched-config",
        user_id="user",
        topic="IELTS",
        mode="ielts",
        exam_config={"mode": "practice", "parts": [1], "topics": {}},
        exam_state=full_mock.serialize(),
    )
    with pytest.raises(ValueError, match="does not match"):
        RealtimeConnection(
            FakeWebSocket(), SessionManager(), FakeProvider(), mode="ielts",
            persistent_conversation=conversation,
        )


def test_same_exam_rejects_parallel_socket_and_resumes_after_release(monkeypatch):
    monkeypatch.setattr(main, "ai_provider", FakeProvider())
    with TestClient(main.app) as client:
        email = f"ielts-socket-{uuid4()}@example.com"
        assert client.post("/api/auth/signup", json={
            "email": email, "password": "password123", "display_name": "IELTS"
        }).status_code == 201
        created = client.post("/api/conversations", json={"mode": "ielts"})
        conversation_id = created.json()["id"]
        path = f"/ws/conversation?conversation_id={conversation_id}&mode=general&voice=browser"

        with client.websocket_connect(path) as first:
            assert first.receive_json()["type"] == "session_ready"
            assert first.receive_json()["state"] == "INTRO"
            assert first.receive_json()["type"] == "assistant_text"
            prompt = first.receive_json()
            assert prompt["type"] == "voice_mode"
            first.send_json({"type": "exam_prompt_played", "promptId": prompt["promptId"]})
            assert first.receive_json()["type"] == "ready"
            with pytest.raises(WebSocketDisconnect) as rejected, client.websocket_connect(path):
                pass
            assert rejected.value.code == 4410

        with client.websocket_connect(path) as resumed:
            assert resumed.receive_json()["type"] == "session_ready"
            state = resumed.receive_json()
            assert state["type"] == "exam_state"
            assert state["state"] == "INTRO"
            assert resumed.receive_json()["type"] == "assistant_text"
            prompt = resumed.receive_json()
            assert prompt["type"] == "voice_mode"
            resumed.send_json({"type": "exam_prompt_played", "promptId": prompt["promptId"]})
            assert resumed.receive_json()["type"] == "ready"
        saved = client.get(f"/api/conversations/{conversation_id}").json()
        assert sum(message["role"] == "assistant" for message in saved["messages"]) == 1
        assert client.post(
            f"/api/conversations/{conversation_id}/end", json={"duration_seconds": 10}
        ).json()["feedback"]["completed"] is False
        with pytest.raises(WebSocketDisconnect) as incomplete_session, client.websocket_connect(path):
            pass
        assert incomplete_session.value.code == 4409


def test_ielts_websocket_requires_a_persisted_owned_conversation():
    with TestClient(main.app) as client:
        with pytest.raises(WebSocketDisconnect) as missing_session, client.websocket_connect("/ws/conversation?mode=ielts"):
            pass
        assert missing_session.value.code == 4403
