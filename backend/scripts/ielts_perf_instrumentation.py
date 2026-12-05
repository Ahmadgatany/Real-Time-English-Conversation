"""Opt-in, IELTS-only temporary timing wrappers. Import before starting uvicorn."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from functools import wraps
from typing import Any

LOG = logging.getLogger("ielts.perf")
_INSTALLED = False


def _emit(conn: Any, event: str, **fields: Any) -> None:
    # Deliberately allow only identifiers, event labels, counts, and timing fields.
    record = {
        "component": "backend",
        "event": event,
        "wall_ms": round(time.time() * 1000, 3),
        "mono_ms": round(time.perf_counter() * 1000, 3),
        "conversation_id": str(getattr(getattr(conn, "persistent_conversation", None), "id", "") or ""),
        "session_id": str(getattr(getattr(conn, "session", None), "session_id", "") or ""),
        "prompt_id": str(getattr(conn, "active_exam_prompt_id", None) or getattr(conn, "_ielts_perf_prompt_id", "") or ""),
    }
    for key in ("stage", "duration_ms", "bytes", "event_type", "operation", "status", "wall_ms", "mono_ms"):
        if key in fields:
            record[key] = fields[key]
    LOG.info("IELTS_PERF %s", json.dumps(record, separators=(",", ":")))


class _TimedLock:
    def __init__(self, lock: asyncio.Lock, conn: Any):
        self._lock, self._conn = lock, conn
        self._started = 0.0

    async def __aenter__(self):
        self._started = time.perf_counter()
        _emit(self._conn, "lock_acquire_started", stage="ielts_transition_lock")
        await self._lock.acquire()
        _emit(self._conn, "lock_acquired", stage="ielts_transition_lock", duration_ms=round((time.perf_counter() - self._started) * 1000, 3))
        return self

    async def __aexit__(self, exc_type, exc, tb):
        self._lock.release()


class _WebSocketProbe:
    def __init__(self, websocket: Any, conn: Any):
        self._ws, self._conn = websocket, conn
        self._upload_bytes = 0
        self._upload_started = None
        self._audio_open = False
        self._audio_first = False
        self._last_audio_send = None

    def __getattr__(self, name):
        return getattr(self._ws, name)

    async def receive(self):
        message = await self._ws.receive()
        if message.get("bytes") is not None:
            size = len(message["bytes"])
            self._upload_bytes += size
        elif message.get("text"):
            try:
                event_type = json.loads(message["text"]).get("type", "")
            except (ValueError, AttributeError):
                event_type = ""
            if event_type == "audio_start":
                self._upload_bytes = 0
                self._upload_started = time.perf_counter()
                _emit(self._conn, "audio_upload_started", stage="upload")
            elif event_type == "audio_end":
                elapsed = (time.perf_counter() - self._upload_started) * 1000 if self._upload_started is not None else None
                _emit(self._conn, "audio_end_received", stage="upload", bytes=self._upload_bytes, **({"duration_ms": round(elapsed, 3)} if elapsed is not None else {}))
            elif event_type == "exam_prompt_played":
                try:
                    prompt = json.loads(message["text"]).get("promptId")
                    if prompt:
                        self._conn._ielts_perf_prompt_id = prompt
                except (ValueError, AttributeError):
                    pass
                _emit(self._conn, "prompt_ack_received", stage="prompt_ack")
        return message

    async def send_json(self, data, *args, **kwargs):
        kind = data.get("type", "") if isinstance(data, dict) else ""
        if kind == "assistant_text" and data.get("promptId"):
            self._conn.active_exam_prompt_id = data["promptId"]
            self._conn._ielts_perf_prompt_id = data["promptId"]
        if kind == "audio_start":
            self._audio_open, self._audio_first = True, False
            self._last_audio_send = None
        result = await self._ws.send_json(data, *args, **kwargs)
        if kind in {"assistant_text", "exam_state", "audio_start", "audio_end", "processing"}:
            _emit(self._conn, "ws_json_sent", event_type=kind)
        if kind == "audio_end":
            if self._last_audio_send is not None:
                _emit(self._conn, "audio_bytes_last_sent", stage="audio_transfer", bytes=self._last_audio_send[2], wall_ms=self._last_audio_send[0], mono_ms=self._last_audio_send[1])
            self._audio_open = False
        return result

    async def send_bytes(self, data, *args, **kwargs):
        first = self._audio_open and not self._audio_first
        if self._audio_open:
            self._audio_first = True
        result = await self._ws.send_bytes(data, *args, **kwargs)
        if self._audio_open:
            self._last_audio_send = (round(time.time() * 1000, 3), round(time.perf_counter() * 1000, 3), len(data))
            if first:
                _emit(self._conn, "audio_bytes_first_sent", stage="audio_transfer", bytes=len(data))
        return result


class _ProviderProbe:
    def __init__(self, provider: Any, conn: Any):
        self._provider, self._conn = provider, conn

    def __getattr__(self, name):
        return getattr(self._provider, name)

    async def transcribe(self, audio, content_type):
        start = time.perf_counter()
        _emit(self._conn, "stt_started", stage="stt")
        try:
            return await self._provider.transcribe(audio, content_type)
        finally:
            _emit(self._conn, "stt_completed", stage="stt", duration_ms=round((time.perf_counter() - start) * 1000, 3), bytes=len(audio))

    async def synthesize(self, text):
        start = time.perf_counter()
        _emit(self._conn, "tts_started", stage="tts")
        try:
            async for audio in self._provider.synthesize(text):
                yield audio
        finally:
            _emit(self._conn, "tts_completed", stage="tts", duration_ms=round((time.perf_counter() - start) * 1000, 3))


def _wrap_method(cls, name, stage):
    original = getattr(cls, name)
    if getattr(original, "_ielts_perf_wrapped", False):
        return

    @wraps(original)
    async def timed(self, *args, **kwargs):
        if getattr(self, "mode", None) != "ielts":
            return await original(self, *args, **kwargs)
        start = time.perf_counter()
        fields = {"stage": stage}
        if name == "_persist_usage":
            fields["operation"] = kwargs.get("operation", args[0] if args else "unknown")
        _emit(self, stage + "_started", **fields)
        try:
            return await original(self, *args, **kwargs)
        finally:
            _emit(self, stage + "_completed", duration_ms=round((time.perf_counter() - start) * 1000, 3), **fields)

    timed._ielts_perf_wrapped = True
    setattr(cls, name, timed)


def install() -> None:
    """Install wrappers before serving; wrappers are inert for non-IELTS connections."""
    global _INSTALLED
    if _INSTALLED:
        return
    from app.services.realtime.connection import RealtimeConnection

    original_init = RealtimeConnection.__init__

    @wraps(original_init)
    def init(self, *args, **kwargs):
        original_init(self, *args, **kwargs)
        if self.mode != "ielts":
            return
        self.websocket = _WebSocketProbe(self.websocket, self)
        self.ai_provider = _ProviderProbe(self.ai_provider, self)
        self.ielts_transition_lock = _TimedLock(self.ielts_transition_lock, self)
        _emit(self, "connection_instrumented", stage="connection")

    RealtimeConnection.__init__ = init
    for method, stage in (
        ("_process_utterance", "answer_processing"),
        ("_persist_usage", "usage_persistence"),
        ("_handle_ielts_transcript", "ielts_transition"),
        ("_persist_ielts_answer", "answer_state_persistence"),
        ("_send_exam_state", "exam_state_send"),
        ("_send_assistant_response", "examiner_prompt_delivery"),
    ):
        _wrap_method(RealtimeConnection, method, stage)
    _INSTALLED = True

