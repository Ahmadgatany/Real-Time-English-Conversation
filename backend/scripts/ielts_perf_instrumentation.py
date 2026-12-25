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
        "turn_id": str(getattr(conn, "_ielts_perf_turn_id", "") or ""),
        "prompt_id": str(getattr(conn, "active_exam_prompt_id", None) or getattr(conn, "_ielts_perf_prompt_id", "") or ""),
    }
    for key in ("stage", "duration_ms", "bytes", "event_type", "operation", "status", "wall_ms", "mono_ms", "chunks", "error_type", "request_id", "has_text"):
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
                try:
                    self._conn._ielts_perf_turn_id = json.loads(message["text"]).get("perfTurnId", "")
                except (ValueError, AttributeError):
                    self._conn._ielts_perf_turn_id = ""
                self._upload_bytes = 0
                self._upload_started = time.perf_counter()
                _emit(self._conn, "audio_upload_started", stage="upload")
            elif event_type == "audio_end":
                try:
                    end_turn_id = json.loads(message["text"]).get("perfTurnId")
                    if end_turn_id:
                        self._conn._ielts_perf_turn_id = end_turn_id
                except (ValueError, AttributeError):
                    pass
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
        started = time.perf_counter()
        result = await self._ws.send_json(data, *args, **kwargs)
        if kind in {"assistant_text", "exam_state", "audio_start", "audio_end", "processing"}:
            _emit(self._conn, "ws_json_sent", event_type=kind, duration_ms=round((time.perf_counter() - started) * 1000, 3))
        if kind == "audio_end":
            if self._last_audio_send is not None:
                _emit(self._conn, "audio_bytes_last_sent", stage="audio_transfer", bytes=self._last_audio_send[2], wall_ms=self._last_audio_send[0], mono_ms=self._last_audio_send[1])
            self._audio_open = False
        return result

    async def send_bytes(self, data, *args, **kwargs):
        first = self._audio_open and not self._audio_first
        if self._audio_open:
            self._audio_first = True
        started = time.perf_counter()
        result = await self._ws.send_bytes(data, *args, **kwargs)
        if self._audio_open:
            self._last_audio_send = (round(time.time() * 1000, 3), round(time.perf_counter() * 1000, 3), len(data))
            if first:
                _emit(self._conn, "audio_bytes_first_sent", stage="audio_transfer", bytes=len(data), duration_ms=round((time.perf_counter() - started) * 1000, 3))
        return result


class _ProviderProbe:
    def __init__(self, provider: Any, conn: Any):
        self._provider, self._conn = provider, conn

    def __getattr__(self, name):
        return getattr(self._provider, name)

    async def transcribe(self, audio, content_type):
        start = time.perf_counter()
        turn_id = str(getattr(self._conn, "_ielts_perf_turn_id", "") or "")
        request_id = f"{turn_id}:stt" if turn_id else ""
        _emit(self._conn, "stt_started", stage="stt", request_id=request_id)
        try:
            transcript = await self._provider.transcribe(audio, content_type)
        except asyncio.CancelledError:
            _emit(self._conn, "stt_cancelled", stage="stt", duration_ms=round((time.perf_counter() - start) * 1000, 3), bytes=len(audio), request_id=request_id, status="cancelled")
            raise
        except Exception as error:
            _emit(self._conn, "stt_failed", stage="stt", duration_ms=round((time.perf_counter() - start) * 1000, 3), bytes=len(audio), request_id=request_id, status="failed", error_type=type(error).__name__)
            raise
        _emit(self._conn, "stt_response_received", stage="stt_response", duration_ms=round((time.perf_counter() - start) * 1000, 3), request_id=request_id, has_text=bool(transcript and transcript.strip()))
        _emit(self._conn, "stt_completed", stage="stt", duration_ms=round((time.perf_counter() - start) * 1000, 3), bytes=len(audio), request_id=request_id, status="completed")
        return transcript

    async def synthesize(self, text):
        start = time.perf_counter()
        count = 0
        total_bytes = 0
        completed = False
        _emit(self._conn, "tts_started", stage="tts_request")
        try:
            async for audio in self._provider.synthesize(text):
                count += 1
                total_bytes += len(audio)
                if count == 1:
                    _emit(self._conn, "tts_first_audio_available", stage="tts_first_audio", bytes=len(audio), duration_ms=round((time.perf_counter() - start) * 1000, 3))
                _emit(self._conn, "tts_audio_chunk_available", stage="tts_chunk", bytes=len(audio), chunks=count)
                yield audio
            completed = True
        except asyncio.CancelledError:
            _emit(self._conn, "tts_cancelled", stage="tts", duration_ms=round((time.perf_counter() - start) * 1000, 3), chunks=count, bytes=total_bytes)
            raise
        except Exception as error:
            _emit(self._conn, "tts_failed", stage="tts", duration_ms=round((time.perf_counter() - start) * 1000, 3), chunks=count, bytes=total_bytes, error_type=type(error).__name__)
            raise
        finally:
            if completed and count and total_bytes:
                _emit(self._conn, "tts_generation_complete", stage="tts_complete", duration_ms=round((time.perf_counter() - start) * 1000, 3), chunks=count, bytes=total_bytes)
            _emit(self._conn, "tts_iterator_closed", stage="tts", duration_ms=round((time.perf_counter() - start) * 1000, 3), chunks=count, bytes=total_bytes)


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
        candidate_method = None
        candidate_original = None
        if name == "_handle_ielts_transcript" and getattr(self, "ielts_exam", None) is not None:
            candidate_method = self.ielts_exam
            candidate_original = candidate_method.handle_candidate

            @wraps(candidate_original)
            def timed_candidate(*candidate_args, **candidate_kwargs):
                candidate_started = time.perf_counter()
                _emit(self, "state_processing_started", stage="state_processing")
                try:
                    result = candidate_original(*candidate_args, **candidate_kwargs)
                except Exception as error:
                    _emit(self, "state_processing_failed", stage="state_processing", duration_ms=round((time.perf_counter() - candidate_started) * 1000, 3), status="failed", error_type=type(error).__name__)
                    raise
                _emit(self, "state_processing_completed", stage="state_processing", duration_ms=round((time.perf_counter() - candidate_started) * 1000, 3), status="completed")
                return result

            candidate_method.handle_candidate = timed_candidate
        try:
            result = await original(self, *args, **kwargs)
        except asyncio.CancelledError:
            _emit(self, stage + "_cancelled", duration_ms=round((time.perf_counter() - start) * 1000, 3), status="cancelled", **fields)
            raise
        except Exception as error:
            _emit(self, stage + "_failed", duration_ms=round((time.perf_counter() - start) * 1000, 3), status="failed", error_type=type(error).__name__, **fields)
            raise
        finally:
            if candidate_method is not None and candidate_original is not None:
                del candidate_method.handle_candidate
        _emit(self, stage + "_completed", duration_ms=round((time.perf_counter() - start) * 1000, 3), status="completed", **fields)
        return result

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
        ("_persist_ielts_metadata", "exam_state_persistence"),
        ("_send_exam_state", "exam_state_send"),
        ("_send_assistant_response", "examiner_prompt_delivery"),
    ):
        _wrap_method(RealtimeConnection, method, stage)
    _INSTALLED = True

