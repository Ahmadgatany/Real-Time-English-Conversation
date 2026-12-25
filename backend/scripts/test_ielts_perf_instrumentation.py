import asyncio
import json
import logging

from scripts.ielts_perf_instrumentation import _ProviderProbe, _WebSocketProbe, _emit


def test_ielts_perf_emits_only_allowlisted_metadata(caplog):
    class Connection:
        mode = "ielts"
        active_exam_prompt_id = "prompt-1"
        _ielts_perf_prompt_id = ""
        _ielts_perf_turn_id = "turn-1"
        persistent_conversation = type("Conversation", (), {"id": "conversation-1"})()
        session = type("Session", (), {"session_id": "session-1"})()

    caplog.set_level(logging.INFO, logger="ielts.perf")
    _emit(Connection(), "stt_completed", stage="stt", duration_ms=123.4, bytes=456, secret="do-not-log", transcript="private words")
    payload = json.loads(next(record.message.split("IELTS_PERF ", 1)[1] for record in caplog.records if "IELTS_PERF " in record.message))
    assert payload["conversation_id"] == "conversation-1"
    assert payload["session_id"] == "session-1"
    assert payload["prompt_id"] == "prompt-1"
    assert payload["turn_id"] == "turn-1"
    assert payload["duration_ms"] == 123.4
    assert "secret" not in payload and "transcript" not in payload
    assert "private words" not in caplog.text and "do-not-log" not in caplog.text


def test_ielts_perf_tts_distinguishes_first_audio_from_generation_completion(caplog):
    class Connection:
        mode = "ielts"
        active_exam_prompt_id = "prompt-2"
        _ielts_perf_prompt_id = ""
        persistent_conversation = None
        session = None

    class Provider:
        async def synthesize(self, _text):
            yield b"complete-wav"

    async def consume():
        return [chunk async for chunk in _ProviderProbe(Provider(), Connection()).synthesize("private examiner text")]

    caplog.set_level(logging.INFO, logger="ielts.perf")
    assert asyncio.run(consume()) == [b"complete-wav"]
    events = [json.loads(record.message.split("IELTS_PERF ", 1)[1]) for record in caplog.records if "IELTS_PERF " in record.message]
    first_audio = next(event for event in events if event["event"] == "tts_first_audio_available")
    completed = next(event for event in events if event["event"] == "tts_generation_complete")
    assert first_audio["prompt_id"] == completed["prompt_id"] == "prompt-2"
    assert first_audio["bytes"] == completed["bytes"] == len(b"complete-wav")
    assert first_audio["duration_ms"] <= completed["duration_ms"]
    assert "private examiner text" not in caplog.text


def test_ielts_perf_tts_records_partial_output_then_failure(caplog):
    class Connection:
        mode = "ielts"
        active_exam_prompt_id = "prompt-failed"
        _ielts_perf_prompt_id = ""
        persistent_conversation = None
        session = None

    class Provider:
        async def synthesize(self, _text):
            yield b"partial"
            raise RuntimeError("provider failure")

    async def consume():
        return [chunk async for chunk in _ProviderProbe(Provider(), Connection()).synthesize("private text")]

    caplog.set_level(logging.INFO, logger="ielts.perf")
    try:
        asyncio.run(consume())
    except RuntimeError:
        pass
    else:
        raise AssertionError("expected provider failure")
    events = [json.loads(record.message.split("IELTS_PERF ", 1)[1]) for record in caplog.records if "IELTS_PERF " in record.message]
    failed = next(event for event in events if event["event"] == "tts_failed")
    assert failed["prompt_id"] == "prompt-failed"
    assert failed["chunks"] == 1 and failed["bytes"] == len(b"partial")
    assert failed["error_type"] == "RuntimeError"
    assert not any(event["event"] == "tts_generation_complete" for event in events)
    assert "private text" not in caplog.text and "provider failure" not in caplog.text


def test_websocket_probe_correlates_upload_with_diagnostic_turn_id():
    class Connection:
        mode = "ielts"
        active_exam_prompt_id = None
        _ielts_perf_prompt_id = ""
        _ielts_perf_turn_id = ""
        persistent_conversation = None
        session = None

    class WebSocket:
        def __init__(self):
            self.messages = [
                {"text": json.dumps({"type": "audio_start", "perfTurnId": "capture-turn-7"})},
                {"bytes": b"audio"},
                {"text": json.dumps({"type": "audio_end", "perfTurnId": "capture-turn-7"})},
            ]

        async def receive(self):
            return self.messages.pop(0)

    async def consume():
        connection = Connection()
        probe = _WebSocketProbe(WebSocket(), connection)
        for _ in range(3):
            await probe.receive()
        return connection._ielts_perf_turn_id

    assert asyncio.run(consume()) == "capture-turn-7"
