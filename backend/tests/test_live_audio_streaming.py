import asyncio
import base64
from collections.abc import AsyncIterator
import json

import pytest

from app.core.config import Settings
from app.services.realtime.connection import RealtimeConnection
from app.services.sessions.manager import SessionManager


class FakeProvider:
    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or Settings()


class FakeWebSocket:
    def __init__(self) -> None:
        self.sent: list[tuple[str, object]] = []

    async def send_json(self, message: dict) -> None:
        self.sent.append(("json", message))

    async def send_bytes(self, message: bytes) -> None:
        self.sent.append(("bytes", message))

    async def accept(self) -> None:
        pass

    async def receive(self) -> dict:
        return {"type": "websocket.disconnect"}


class FakeLiveSession:
    def __init__(self, events: list[dict], before_turn_complete=None) -> None:
        self.events = events
        self.before_turn_complete = before_turn_complete
        self.sent_audio: list[bytes] = []
        self.activity_events: list[str] = []

    async def connect(self) -> None:
        pass

    async def start_activity(self) -> None:
        self.activity_events.append("start")

    async def end_activity(self) -> None:
        self.activity_events.append("end")

    async def send_audio(self, pcm: bytes) -> None:
        self.sent_audio.append(pcm)

    async def close(self) -> None:
        pass

    async def receive(self) -> AsyncIterator[dict]:
        for event in self.events:
            if event.get("serverContent", {}).get("turnComplete") and self.before_turn_complete:
                self.before_turn_complete()
            yield event


def audio_event(pcm: bytes) -> dict:
    return {"serverContent": {"modelTurn": {"parts": [{
        "inlineData": {"data": base64.b64encode(pcm).decode("ascii")}
    }]}}}


def test_live_pcm_chunks_are_forwarded_in_order_before_turn_complete() -> None:
    observed_before_complete: list[tuple[str, object]] = []

    async def scenario() -> list[tuple[str, object]]:
        websocket = FakeWebSocket()
        connection = RealtimeConnection(websocket, SessionManager(), FakeProvider())
        connection.session = connection.session_manager.create()
        connection._start_latency_turn()
        connection.live_session = FakeLiveSession(
            [audio_event(b"\x01\x00"), audio_event(b"\x02\x00"), {"serverContent": {"turnComplete": True}}],
            before_turn_complete=lambda: observed_before_complete.extend(websocket.sent),
        )
        await connection._receive_live_events()
        return websocket.sent

    sent = asyncio.run(scenario())
    assert [payload for kind, payload in sent if kind == "bytes"] == [b"\x01\x00", b"\x02\x00"]
    types = [payload.get("type") for kind, payload in sent if kind == "json"]
    assert types.count("audio_start") == 1
    assert types.count("audio_chunk") == 2
    assert types.index("audio_start") < types.index("audio_chunk") < types.index("audio_end")
    chunk_events = [payload for kind, payload in sent if kind == "json" and payload.get("type") == "audio_chunk"]
    assert [payload["sequence"] for payload in chunk_events] == [0, 1]
    assert {payload["streamId"] for payload in chunk_events} == {1}
    start_event = next(payload for kind, payload in sent if kind == "json" and payload.get("type") == "audio_start")
    assert (start_event["sampleRateHz"], start_event["channels"], start_event["pcmFormat"]) == (24_000, 1, "s16le")
    assert any(kind == "bytes" for kind, _ in observed_before_complete)
    report = next(payload for kind, payload in sent if kind == "json" and payload.get("type") == "latency_metrics")
    assert report["endOfSpeechToFirstAudioMs"] is not None
    assert report["endOfSpeechToFirstAudioSentMs"] is not None
    assert report["audioGenerationCompleteMs"] is not None


def test_buffered_output_waits_for_turn_complete_then_sends_complete_pcm() -> None:
    observed_before_complete: list[tuple[str, object]] = []

    async def scenario() -> tuple[list[tuple[str, object]], RealtimeConnection]:
        websocket = FakeWebSocket()
        connection = RealtimeConnection(websocket, SessionManager(), FakeProvider(Settings(audio_transport_mode="buffered")))
        connection.session = connection.session_manager.create()
        connection._start_latency_turn()
        connection.live_session = FakeLiveSession(
            [audio_event(b"\x01\x00"), audio_event(b"\x02\x00"), {"serverContent": {"turnComplete": True}}],
            before_turn_complete=lambda: observed_before_complete.extend(websocket.sent),
        )
        await connection._receive_live_events()
        return websocket.sent, connection

    sent, connection = asyncio.run(scenario())
    assert not any(kind == "bytes" for kind, _ in observed_before_complete)
    assert not any(payload.get("type") in {"audio_start", "audio_chunk", "audio_end"} for kind, payload in observed_before_complete if kind == "json")
    assert [payload for kind, payload in sent if kind == "bytes"] == [b"\x01\x00", b"\x02\x00"]
    json_events = [payload for kind, payload in sent if kind == "json"]
    start_event = next(event for event in json_events if event.get("type") == "audio_start")
    chunk_events = [event for event in json_events if event.get("type") == "audio_chunk"]
    end_event = next(event for event in json_events if event.get("type") == "audio_end")
    assert start_event["buffered"] is True and start_event["streaming"] is False
    assert (start_event["sampleRateHz"], start_event["channels"], start_event["pcmFormat"]) == (24_000, 1, "s16le")
    assert [event["sequence"] for event in chunk_events] == [0, 1]
    assert {event["streamId"] for event in chunk_events} == {start_event["streamId"]}
    assert end_event["chunkCount"] == 2
    assert connection.buffered_live_audio_chunks == []


def test_buffered_empty_and_interrupted_turns_discard_audio() -> None:
    async def run(events: list[dict]) -> tuple[list[tuple[str, object]], RealtimeConnection]:
        websocket = FakeWebSocket()
        connection = RealtimeConnection(websocket, SessionManager(), FakeProvider(Settings(audio_transport_mode="buffered")))
        connection.session = connection.session_manager.create()
        connection._start_latency_turn()
        connection.live_session = FakeLiveSession(events)
        await connection._receive_live_events()
        return websocket.sent, connection

    empty_sent, empty_connection = asyncio.run(run([{"serverContent": {"turnComplete": True}}]))
    assert not any(kind == "bytes" for kind, _ in empty_sent)
    assert not any(payload.get("type") == "audio_start" for kind, payload in empty_sent if kind == "json")
    assert empty_connection.buffered_live_audio_chunks == []

    interrupted_sent, interrupted_connection = asyncio.run(run([audio_event(b"\x01\x00"), {"serverContent": {"interrupted": True}}]))
    interrupted_json = [payload for kind, payload in interrupted_sent if kind == "json"]
    assert not any(kind == "bytes" for kind, _ in interrupted_sent)
    assert not any(payload.get("type") == "audio_start" for payload in interrupted_json)
    assert any(payload.get("type") == "response_interrupted" for payload in interrupted_json)
    assert interrupted_connection.buffered_live_audio_chunks == []


def test_buffered_cancellation_and_receiver_error_discard_audio() -> None:
    class WaitingAfterAudio:
        async def receive(self) -> AsyncIterator[dict]:
            yield audio_event(b"\x01\x00")
            await asyncio.Event().wait()

    class ErrorAfterAudio:
        async def receive(self) -> AsyncIterator[dict]:
            yield audio_event(b"\x01\x00")
            raise RuntimeError("simulated Live receiver error")

    async def execute(session) -> tuple[list[tuple[str, object]], RealtimeConnection]:
        websocket = FakeWebSocket()
        connection = RealtimeConnection(websocket, SessionManager(), FakeProvider(Settings(audio_transport_mode="buffered")))
        connection.session = connection.session_manager.create()
        connection._start_latency_turn()
        connection.live_session = session
        task = asyncio.create_task(connection._receive_live_events())
        await asyncio.sleep(0)
        if isinstance(session, WaitingAfterAudio):
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            await task
        return websocket.sent, connection

    cancelled_sent, cancelled_connection = asyncio.run(execute(WaitingAfterAudio()))
    assert not any(kind == "bytes" for kind, _ in cancelled_sent)
    assert cancelled_connection.buffered_live_audio_chunks == []

    error_sent, error_connection = asyncio.run(execute(ErrorAfterAudio()))
    assert not any(kind == "bytes" for kind, _ in error_sent)
    assert any(payload.get("type") == "error" for kind, payload in error_sent if kind == "json")
    assert error_connection.buffered_live_audio_chunks == []


def test_buffered_mode_uses_the_same_live_session_and_incremental_input(monkeypatch) -> None:
    import app.services.realtime.connection as connection_module

    created: list[FakeLiveSession] = []
    setups: list[tuple[str, str]] = []

    class SharedLiveSession(FakeLiveSession):
        def __init__(self, settings, *, system_instruction: str) -> None:
            super().__init__([])
            self.settings = settings
            setups.append((settings.gemini_live_model, system_instruction))
            created.append(self)

        async def receive(self) -> AsyncIterator[dict]:
            await asyncio.Event().wait()
            yield {}

    monkeypatch.setattr(connection_module, "GeminiLiveSession", SharedLiveSession)

    class InputSocket(FakeWebSocket):
        def __init__(self) -> None:
            super().__init__()
            self.incoming = [
                {"type": "websocket.receive", "text": json.dumps({"type": "audio_start", "contentType": "audio/pcm;rate=16000"})},
                {"type": "websocket.receive", "bytes": b"\x10\x00\x20\x00"},
                {"type": "websocket.receive", "text": json.dumps({"type": "audio_end"})},
                {"type": "websocket.disconnect"},
            ]

        async def receive(self) -> dict:
            return self.incoming.pop(0)

    async def execute(mode: str) -> tuple[list[tuple[str, object]], list[str], list[bytes]]:
        socket = InputSocket()
        connection = RealtimeConnection(socket, SessionManager(), FakeProvider(Settings(audio_transport_mode=mode)))
        await connection.run()
        ready = next(payload for kind, payload in socket.sent if kind == "json" and payload.get("type") == "session_ready")
        return socket.sent, [ready["outputTransportMode"]], created[-1].sent_audio

    incremental = asyncio.run(execute("incremental"))
    buffered = asyncio.run(execute("buffered"))
    assert incremental[1] == ["incremental"]
    assert buffered[1] == ["buffered"]
    assert incremental[2] == buffered[2] == [b"\x10\x00\x20\x00"]
    assert setups[0] == setups[1]


def test_live_interruption_ends_stream_and_signals_frontend() -> None:
    async def scenario() -> list[tuple[str, object]]:
        websocket = FakeWebSocket()
        connection = RealtimeConnection(websocket, SessionManager(), FakeProvider())
        connection.session = connection.session_manager.create()
        connection._start_latency_turn()
        connection.live_session = FakeLiveSession([audio_event(b"\x01\x00"), {"serverContent": {"interrupted": True}}])
        await connection._receive_live_events()
        return websocket.sent

    sent = asyncio.run(scenario())
    json_events = [payload for kind, payload in sent if kind == "json"]
    assert any(event.get("type") == "audio_end" and event.get("interrupted") for event in json_events)
    assert any(event.get("type") == "response_interrupted" for event in json_events)
    assert not any(event.get("type") == "latency_metrics" for event in json_events)


def test_live_receiver_propagates_cancellation() -> None:
    class WaitingLiveSession:
        async def receive(self) -> AsyncIterator[dict]:
            await asyncio.Event().wait()
            yield {}

    async def scenario() -> None:
        connection = RealtimeConnection(FakeWebSocket(), SessionManager(), FakeProvider())
        connection.live_session = WaitingLiveSession()
        task = asyncio.create_task(connection._receive_live_events())
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())


def test_disconnect_does_not_issue_another_websocket_receive() -> None:
    class DisconnectSocket(FakeWebSocket):
        def __init__(self) -> None:
            super().__init__()
            self.receive_count = 0

        async def receive(self) -> dict:
            self.receive_count += 1
            if self.receive_count == 1:
                return {"type": "websocket.disconnect"}
            raise AssertionError("receive called again after disconnect")

    async def scenario() -> int:
        socket = DisconnectSocket()
        await RealtimeConnection(socket, SessionManager(), FakeProvider()).run()
        return socket.receive_count

    assert asyncio.run(scenario()) == 1


def test_disconnect_discards_unfinished_audio_and_live_turn_state() -> None:
    class PartialAudioSocket(FakeWebSocket):
        async def receive(self) -> dict:
            if not hasattr(self, "received"):
                self.received = True
                return {"type": "websocket.receive", "bytes": b"partial audio"}
            return {"type": "websocket.disconnect"}

    async def scenario() -> RealtimeConnection:
        connection = RealtimeConnection(PartialAudioSocket(), SessionManager(), FakeProvider(Settings(audio_transport_mode="buffered")))
        class WaitingLiveSession(FakeLiveSession):
            async def send_audio(self, pcm: bytes) -> None:
                self.sent_audio.append(pcm)

            async def receive(self) -> AsyncIterator[dict]:
                await asyncio.Event().wait()
                yield {}
        connection.live_transcript = "unfinished transcript"
        connection.live_response_text = "unfinished response"
        connection.buffered_live_audio_chunks = [b"unfinished pcm"]
        async def start_fake_live() -> bool:
            connection.live_session = WaitingLiveSession([])
            connection.live_receiver_task = asyncio.create_task(connection._receive_live_events())
            return True
        connection._start_live_if_enabled = start_fake_live
        await connection.run()
        return connection

    connection = asyncio.run(scenario())
    assert connection.audio_buffer == bytearray()
    assert connection.live_transcript == ""
    assert connection.live_response_text == ""
    assert connection.live_audio_open is False
    assert connection.buffered_live_audio_chunks == []
