import asyncio
import logging
import re
from uuid import uuid4

import httpx
import pytest

from app.core.config import Settings
from app.services.ai.ielts_stt import IELTSInstrumentedSTT
from app.services.ai.providers import GeminiProvider, GeminiProviderError
from app.services.realtime.connection import RealtimeConnection
from app.services.sessions.manager import SessionManager


@pytest.fixture(autouse=True)
def enable_and_restore_logging():
    previous_disable_level = logging.root.manager.disable
    names = ("app.services.ai.ielts_stt", "app.services.realtime.connection")
    previous = [(logging.getLogger(name), logging.getLogger(name).disabled, logging.getLogger(name).propagate, logging.getLogger(name).level) for name in names]
    logging.disable(logging.NOTSET)
    for name in names:
        logger = logging.getLogger(name)
        logger.disabled = False
        logger.propagate = True
        logger.setLevel(logging.INFO)
    yield
    for logger, disabled, propagate, level in previous:
        logger.disabled = disabled
        logger.propagate = propagate
        logger.setLevel(level)
    logging.disable(previous_disable_level)


class TracingClient:
    calls = 0
    mode = "success"

    def __init__(self, *, timeout):
        self.timeout = timeout

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    async def post(self, _url, *, extensions=None, **_kwargs):
        type(self).calls += 1
        trace = (extensions or {}).get("trace")
        if trace:
            for name in ("http11.send_request_body.started", "http11.send_request_body.complete", "http11.receive_response_headers.started"):
                await trace(name, {})
                await asyncio.sleep(0.002)
            if self.mode == "timeout" and type(self).calls == 1:
                raise httpx.ReadTimeout("private provider detail")
            await trace("http11.receive_response_headers.complete", {})
            await trace("http11.receive_response_body.started", {})
            await trace("http11.receive_response_body.complete", {})
        if self.mode == "timeout" and type(self).calls == 1:
            raise httpx.ReadTimeout("private provider detail")
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "private candidate transcript"}]}}]})


def _provider(monkeypatch, *, retries=1):
    TracingClient.calls = 0
    monkeypatch.setattr(httpx, "AsyncClient", TracingClient)
    provider = GeminiProvider(Settings(gemini_api_key="private-api-key", gemini_max_retries=retries, gemini_timeout_seconds=7))
    return IELTSInstrumentedSTT(provider.settings, provider)


def test_ielts_stt_logs_correlated_success_attempt_and_safe_stage_timings(monkeypatch, caplog):
    provider = _provider(monkeypatch, retries=0)
    turn_id = str(uuid4())
    TracingClient.mode = "success"
    caplog.set_level(logging.INFO, logger="app.services.ai.ielts_stt")
    transcript = asyncio.run(provider.transcribe(b"private-audio-bytes", "audio/webm;codecs=opus", turn_id=turn_id))

    assert transcript == "private candidate transcript"
    attempt = next(record.message for record in caplog.records if "IELTS_STT_ATTEMPT" in record.message)
    assert f"turn_id={turn_id}" in attempt
    assert "attempt=1 total_attempts=1" in attempt
    assert "outcome=success" in attempt
    assert "audio_bytes=19" in attempt
    assert "content_type=audio/webm" in attempt
    assert "request_body_upload_ms=" in attempt and "response_headers_wait_ms=" in attempt and "response_body_download_ms=" in attempt
    upload_ms = float(re.search(r"request_body_upload_ms=([0-9.]+)", attempt).group(1))
    response_wait_ms = float(re.search(r"response_headers_wait_ms=([0-9.]+)", attempt).group(1))
    assert upload_ms >= 1 and response_wait_ms >= 1
    joined = "\n".join(record.message for record in caplog.records)
    assert "private candidate transcript" not in joined
    assert "private-audio-bytes" not in joined
    assert "private-api-key" not in joined


def test_ielts_stt_logs_each_failed_attempt_retry_delay_and_final_success(monkeypatch, caplog):
    provider = _provider(monkeypatch, retries=1)
    TracingClient.mode = "timeout"
    turn_id = str(uuid4())
    caplog.set_level(logging.INFO, logger="app.services.ai.ielts_stt")
    assert asyncio.run(provider.transcribe(b"audio", "audio/webm", turn_id=turn_id)) == "private candidate transcript"

    attempts = [record.message for record in caplog.records if "IELTS_STT_ATTEMPT" in record.message]
    assert len(attempts) == 2
    assert all(f"turn_id={turn_id}" in item for item in attempts)
    assert "attempt=1 total_attempts=2" in attempts[0]
    assert "outcome=retry" in attempts[0] and "exception_category=ReadTimeout" in attempts[0]
    assert "backoff_seconds=1.00" in attempts[0]
    assert "attempt=2 total_attempts=2" in attempts[1] and "outcome=success" in attempts[1]
    assert "duration_ms=" in attempts[0] and "timeout_seconds=7" in attempts[0]


def test_ielts_stt_logs_final_failure_with_attempt_count_and_status(monkeypatch, caplog):
    provider = _provider(monkeypatch, retries=1)
    TracingClient.mode = "timeout"
    TracingClient.calls = 0
    async def always_timeout(self, url, **kwargs):
        type(self).calls += 1
        raise httpx.ReadTimeout("private timeout details")

    monkeypatch.setattr(TracingClient, "post", always_timeout)
    turn_id = str(uuid4())
    caplog.set_level(logging.INFO, logger="app.services.ai.ielts_stt")
    with pytest.raises(GeminiProviderError):
        asyncio.run(provider.transcribe(b"private-audio", "audio/webm", turn_id=turn_id))
    attempts = [record.message for record in caplog.records if "IELTS_STT_ATTEMPT" in record.message]
    assert len(attempts) == 2
    assert "outcome=retry" in attempts[0]
    assert "attempt=2 total_attempts=2" in attempts[1]
    assert "outcome=failure" in attempts[1] and "exception_category=ReadTimeout" in attempts[1]
    assert "private timeout details" not in "\n".join(record.message for record in caplog.records)


def test_ielts_stt_cancellation_is_correlated(monkeypatch, caplog):
    provider = _provider(monkeypatch, retries=0)
    turn_id = str(uuid4())

    async def cancel_request(self, *_args, **_kwargs):
        await asyncio.sleep(10)

    monkeypatch.setattr(TracingClient, "post", cancel_request)

    async def scenario():
        task = asyncio.create_task(provider.transcribe(b"audio", "audio/webm", turn_id=turn_id))
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    caplog.set_level(logging.INFO, logger="app.services.ai.ielts_stt")
    asyncio.run(scenario())
    assert any(f"turn_id={turn_id}" in record.message and "outcome=cancelled" in record.message for record in caplog.records)


def test_websocket_disconnect_is_logged_for_active_ielts_turn(caplog):
    class Socket:
        def __init__(self):
            self.events = []

        async def accept(self):
            pass

        async def receive(self):
            return {"type": "websocket.disconnect"}

        async def send_json(self, event):
            self.events.append(event)

    async def scenario():
        connection = RealtimeConnection(Socket(), SessionManager(), GeminiProvider(Settings()), mode="ielts", voice_mode="browser")
        connection.processing_ielts_turn_id = str(uuid4())
        connection.processing_task = asyncio.create_task(asyncio.sleep(10))
        turn_id = connection.processing_ielts_turn_id
        await connection.run()
        return turn_id

    caplog.set_level(logging.INFO, logger="app.services.realtime.connection")
    turn_id = asyncio.run(scenario())
    assert any(f"turn_id={turn_id}" in record.message and "event=websocket_disconnect" in record.message for record in caplog.records)


def test_audio_start_and_end_propagate_the_same_turn_id_to_stt(caplog):
    class Socket:
        def __init__(self):
            self.events = []

        async def send_json(self, event):
            self.events.append(event)

    class Provider:
        settings = Settings(ielts_tts_mode="legacy")
        captured_turn_id = None

        async def transcribe(self, _audio, _content_type, *, turn_id=None):
            self.captured_turn_id = turn_id
            return ""

    async def scenario():
        socket = Socket()
        provider = Provider()
        connection = RealtimeConnection(socket, SessionManager(), provider, mode="ielts", voice_mode="browser")
        connection.session = connection.session_manager.create()
        connection.ielts_exam.start(100)
        turn_id = str(uuid4())
        await connection._handle_event({"type": "audio_start", "contentType": "audio/webm", "turnId": turn_id})
        connection.audio_buffer.extend(b"candidate-audio")
        await connection._handle_event({"type": "audio_end", "turnId": turn_id, "client_stop_epoch_ms": 1234})
        await connection.processing_task
        return turn_id, provider, socket

    caplog.set_level(logging.INFO, logger="app.services.realtime.connection")
    turn_id, provider, socket = asyncio.run(scenario())
    assert provider.captured_turn_id == turn_id
    messages = "\n".join(record.message for record in caplog.records)
    assert f"turn_id={turn_id}" in messages
    assert "event=audio_end_received audio_bytes=15" in messages
    assert any(event.get("type") == "ready" for event in socket.events)
