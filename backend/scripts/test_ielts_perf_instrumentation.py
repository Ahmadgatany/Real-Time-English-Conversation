import json
import logging

from scripts.ielts_perf_instrumentation import _emit


def test_ielts_perf_emits_only_allowlisted_metadata(caplog):
    class Connection:
        mode = "ielts"
        active_exam_prompt_id = "prompt-1"
        _ielts_perf_prompt_id = ""
        persistent_conversation = type("Conversation", (), {"id": "conversation-1"})()
        session = type("Session", (), {"session_id": "session-1"})()

    caplog.set_level(logging.INFO, logger="ielts.perf")
    _emit(Connection(), "stt_completed", stage="stt", duration_ms=123.4, bytes=456, secret="do-not-log", transcript="private words")
    payload = json.loads(next(record.message.split("IELTS_PERF ", 1)[1] for record in caplog.records if "IELTS_PERF " in record.message))
    assert payload["conversation_id"] == "conversation-1"
    assert payload["session_id"] == "session-1"
    assert payload["prompt_id"] == "prompt-1"
    assert payload["duration_ms"] == 123.4
    assert "secret" not in payload and "transcript" not in payload
    assert "private words" not in caplog.text and "do-not-log" not in caplog.text
