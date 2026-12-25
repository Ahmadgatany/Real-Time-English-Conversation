import asyncio
import base64
import json

import httpx
import pytest

from app.core.config import Settings
from app.services.ai import ielts_streaming_tts as adapter_module
from app.services.ai.ielts_streaming_tts import IELTSStreamingTTS, IELTSStreamingTTSError


def event(kind, **values):
    return "data: " + json.dumps({"event_type": kind, **values})


class FakeResponse:
    status_code = 200
    is_success = True

    def __init__(self, lines, status=200):
        self.lines = lines
        self.status_code = status
        self.is_success = 200 <= status < 300
        self.read_count = 0

    async def aiter_lines(self):
        for line in self.lines:
            self.read_count += 1
            if line == "__block__":
                await asyncio.Event().wait()
            yield line


class FakeClient:
    response = None
    error = None
    last = None

    def __init__(self, **_kwargs):
        self.__class__.last = self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    def stream(self, *_args, **_kwargs):
        return FakeStream(self)


class FakeStream:
    def __init__(self, client):
        self.client = client

    async def __aenter__(self):
        if self.client.error:
            raise self.client.error
        return self.client.response

    async def __aexit__(self, *_args):
        return False


def install_response(monkeypatch, lines, status=200):
    FakeClient.response = FakeResponse(lines, status)
    FakeClient.error = None
    monkeypatch.setattr(adapter_module.httpx, "AsyncClient", FakeClient)


def test_stream_delivers_ordered_pcm_before_interaction_completion(monkeypatch):
    chunks = [b"\x01\x00\x02\x00", b"\x03\x00\x04\x00"]
    lines = []
    for chunk in chunks:
        lines.extend([event("step.delta", delta={"type": "audio", "data": base64.b64encode(chunk).decode()}), ""])
    lines += [event("interaction.completed", interaction={"status": "completed"}), ""]
    install_response(monkeypatch, lines)

    async def scenario():
        stream = IELTSStreamingTTS(Settings(gemini_api_key="test")).stream("Verbatim prompt.")
        first = await anext(stream)
        assert first == chunks[0]
        assert FakeClient.response.read_count < len(lines)
        rest = [chunk async for chunk in stream]
        assert [first, *rest] == chunks

    asyncio.run(scenario())


@pytest.mark.parametrize("lines", [
    [event("interaction.completed", interaction={"status": "completed"}), ""],
    [event("step.delta", delta={"type": "audio", "data": "!!!"}), ""],
    [event("step.delta", delta={"type": "audio", "data": base64.b64encode(b"\x01").decode()}), "", event("interaction.completed", interaction={"status": "completed"}), ""],
])
def test_empty_malformed_and_incomplete_audio_streams_fail(monkeypatch, lines):
    install_response(monkeypatch, lines)

    async def scenario():
        with pytest.raises(IELTSStreamingTTSError):
            _ = [chunk async for chunk in IELTSStreamingTTS(Settings(gemini_api_key="test")).stream("Prompt")]

    asyncio.run(scenario())


def test_http_errors_and_timeouts_are_safely_reported(monkeypatch):
    install_response(monkeypatch, [], status=429)

    async def scenario():
        with pytest.raises(IELTSStreamingTTSError, match="HTTP 429"):
            _ = [chunk async for chunk in IELTSStreamingTTS(Settings(gemini_api_key="test")).stream("Prompt")]

    asyncio.run(scenario())

    FakeClient.error = httpx.ReadTimeout("timeout")
    monkeypatch.setattr(adapter_module.httpx, "AsyncClient", FakeClient)

    async def timeout_scenario():
        with pytest.raises(IELTSStreamingTTSError, match="timed out"):
            _ = [chunk async for chunk in IELTSStreamingTTS(Settings(gemini_api_key="test")).stream("Prompt")]

    asyncio.run(timeout_scenario())


def test_cancelling_stream_closes_the_response_without_retry(monkeypatch):
    chunk = base64.b64encode(b"\x10\x00").decode()
    install_response(monkeypatch, [event("step.delta", delta={"type": "audio", "data": chunk}), "", "__block__"])

    async def scenario():
        stream = IELTSStreamingTTS(Settings(gemini_api_key="test")).stream("Prompt")
        assert await anext(stream) == b"\x10\x00"
        pending = asyncio.create_task(anext(stream))
        await asyncio.sleep(0)
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
        await stream.aclose()

    asyncio.run(scenario())


def test_request_uses_configured_model_voice_and_style(monkeypatch):
    audio = base64.b64encode(b"\x01\x00").decode()
    install_response(monkeypatch, [
        event("step.delta", delta={"type": "audio", "data": audio}),
        "",
        event("interaction.completed", interaction={"status": "completed"}),
        "",
    ])
    captured = {}

    class CapturingClient(FakeClient):
        def stream(self, method, url, **kwargs):
            captured.update(method=method, url=url, **kwargs)
            return FakeStream(self)

    monkeypatch.setattr(adapter_module.httpx, "AsyncClient", CapturingClient)

    async def scenario():
        settings = Settings(
            gemini_api_key="secret",
            gemini_tts_model="gemini-3.8-flash-tts",
            gemini_tts_voice="Charon",
            gemini_tts_style="calm, natural British examiner",
        )
        _ = [chunk async for chunk in IELTSStreamingTTS(settings).stream("Exact text")]

    asyncio.run(scenario())
    assert captured["url"].endswith("/v1beta/interactions")
    assert captured["headers"]["x-goog-api-key"] == "secret"
    assert captured["json"]["model"] == "gemini-3.8-flash-tts"
    assert captured["json"]["input"][0]["content"][0]["text"] == "Exact text"
    assert captured["json"]["stream"] is True
    assert captured["json"]["generation_config"]["speech_config"] == [{"voice": "Charon"}]
    assert captured["json"]["input"][0]["content"][0]["annotations"] == [{
        "type": "speech_metadata",
        "style": "calm, natural British examiner",
    }]
