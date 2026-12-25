import asyncio
import base64
import json
import logging
import time
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from fastapi import WebSocket, WebSocketDisconnect
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.observability import cost_estimate, metrics
from app.db.models import Conversation, Message, UsageRecord
from app.services.ai.live import GeminiLiveSession
from app.services.ai.ielts_streaming_tts import IELTSStreamingTTS, IELTSStreamingTTSError
from app.services.ai.ielts_stt import IELTSInstrumentedSTT
from app.services.ai.providers import GeminiProvider, GeminiProviderError
from app.services.conversation.engine import ConversationEngine
from app.services.conversation.lifecycle import (
    MAX_GENERAL_SESSION_SECONDS,
    finalize_general_conversation,
    general_elapsed_since,
    general_remaining_since,
)
from app.services.ielts.engine import (
    ExamTurn,
    IELTSConfig,
    IELTSExamSession,
    IELTSState,
    InvalidExamTransition,
)
from app.services.sessions.manager import ConversationSession, SessionManager

logger = logging.getLogger(__name__)


class RealtimeConnection:
    def __init__(
        self,
        websocket: WebSocket,
        session_manager: SessionManager,
        ai_provider: GeminiProvider,
        mode: str = "general",
        voice_mode: str = "gemini",
        conversation_engine: ConversationEngine | None = None,
        persistent_conversation: Conversation | None = None,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
        redis: Any | None = None,
    ) -> None:
        self.websocket = websocket
        self.session_manager = session_manager
        self.ai_provider = ai_provider
        self.mode = mode
        self.ielts_stt = IELTSInstrumentedSTT(ai_provider.settings, ai_provider) if mode == "ielts" and isinstance(ai_provider, GeminiProvider) else None
        self.voice_mode = voice_mode if voice_mode in {"gemini", "browser"} else "gemini"
        self.settings: Settings = ai_provider.settings
        self.ielts_tts = IELTSStreamingTTS(self.settings) if mode == "ielts" and self.settings.ielts_tts_mode == "streaming" else None
        self.ielts_tts_lock = asyncio.Lock()
        self.ielts_audio_stream_sequence = 0
        self.active_exam_prompt_text: str | None = None
        self.ielts_tts_usage_tasks: set[asyncio.Task[None]] = set()
        self.audio_transport_mode = self.settings.audio_transport_mode if self.settings.audio_transport_mode in {"incremental", "buffered"} else "incremental"
        self.conversation_engine = conversation_engine or ConversationEngine(self.settings, ai_provider)
        saved_exam = persistent_conversation.exam_state if persistent_conversation and mode == "ielts" else None
        config_data = (persistent_conversation.exam_config if persistent_conversation and persistent_conversation.exam_config else {})
        exam_config = IELTSConfig(
            part1_questions=self.settings.ielts_part1_questions,
            part3_questions=self.settings.ielts_part3_questions,
            preparation_seconds=self.settings.ielts_preparation_seconds,
            long_turn_seconds=self.settings.ielts_long_turn_seconds,
            exam_mode=config_data.get("mode", "full_mock"),
            parts=tuple(config_data.get("parts", (1, 2, 3))),
            topics=config_data.get("topics", {}),
        )
        if mode == "ielts" and saved_exam:
            self.ielts_exam = IELTSExamSession.restore(saved_exam)
            expected_config = IELTSExamSession(exam_config).config
            if (
                self.ielts_exam.config.exam_mode != expected_config.exam_mode
                or self.ielts_exam.config.parts != expected_config.parts
                or self.ielts_exam.config.topics != expected_config.topics
            ):
                raise ValueError("Saved IELTS state does not match the conversation configuration")
        else:
            self.ielts_exam = IELTSExamSession(exam_config) if mode == "ielts" else None
        self.persistent_conversation = persistent_conversation
        self.general_started_at = (
            persistent_conversation.started_at if persistent_conversation else datetime.now(UTC)
        )
        self.session_factory = session_factory
        self.redis = redis
        self.message_sequence = 0
        self.session: ConversationSession | None = None
        self.audio_buffer = bytearray()
        self.content_type = "audio/webm"
        self.processing_task: asyncio.Task[None] | None = None
        self.exam_timer_task: asyncio.Task[None] | None = None
        self.general_timer_task: asyncio.Task[None] | None = None
        self.general_expiration_lock = asyncio.Lock()
        self.general_session_expired = False
        self.ielts_transition_lock = asyncio.Lock()
        self.recording_exam_position: tuple[IELTSState, int, int, int, int] | None = None
        self.active_ielts_turn_id: str | None = None
        self.processing_ielts_turn_id: str | None = None
        self.active_exam_prompt_id: str | None = None
        self.active_exam_turn_id: str | None = None
        self.active_exam_prompt_event: str | None = None
        self.part2_preparation_pending = False
        self.live_session: GeminiLiveSession | None = None
        self.live_receiver_task: asyncio.Task[None] | None = None
        self.live_audio_open = False
        self.live_audio_chunk_sequence = 0
        self.live_audio_stream_sequence = 0
        self.buffered_live_audio_chunks: list[bytes] = []
        self.live_transcript = ""
        self.live_response_text = ""
        self.live_input_audio = bytearray()
        self.live_exam_expected_state: IELTSState | tuple[IELTSState, int, int, int, int] | None = None
        self.live_failed = False
        self.turn_started_at: float | None = None
        self.turn_started_wall: float | None = None
        self.turn_first_text_at: float | None = None
        self.turn_first_audio_at: float | None = None
        self.turn_first_audio_sent_at: float | None = None
        self.turn_audio_sent_at: float | None = None
        self.turn_audio_generation_complete_at: float | None = None
        self.turn_last_chunk_sent_at: float | None = None
        self.turn_chunk_intervals_ms: list[float] = []
        self.turn_last_gemini_chunk_at: float | None = None
        self.turn_gemini_chunk_intervals_ms: list[float] = []
        self.turn_gemini_started_at: float | None = None
        self.turn_synthesis_started_at: float | None = None

    async def run(self) -> None:
        await self.websocket.accept()
        self.session = self.session_manager.create()
        if self.persistent_conversation and self.persistent_conversation.messages:
            for message in sorted(self.persistent_conversation.messages, key=lambda item: item.sequence):
                self.session.add_message(message.role, message.text)
            self.message_sequence = max(message.sequence for message in self.persistent_conversation.messages) + 1
            logger.info("Recovered realtime session messages=%d", len(self.session.messages))
        live_enabled = await self._start_live_if_enabled()
        transport = (
            "live_transcribe_pcm" if live_enabled and self.mode == "ielts"
            else "live_pcm" if live_enabled
            else "legacy_turns"
        )
        logger.info("Realtime session ready mode=%s transport=%s", self.mode, transport)
        try:
            await self.websocket.send_json({
                "type": "session_ready",
                "sessionId": self.session.session_id,
                "voiceMode": self.voice_mode,
                "transport": transport,
                "provider": "gemini",
                "model": self.settings.gemini_live_transcribe_model if transport == "live_transcribe_pcm" else self.settings.gemini_live_model if transport == "live_pcm" else self.settings.gemini_transcribe_model if self.mode == "ielts" else self.settings.gemini_model,
                "streamingMode": (
                    "streaming_gemini_live_transcription" if transport == "live_transcribe_pcm" else "incremental_gemini_live_pcm" if self.audio_transport_mode == "incremental" else "buffered_gemini_live_pcm_output"
                ) if transport in {"live_pcm", "live_transcribe_pcm"} else "legacy_buffered_turns",
                "outputTransportMode": "transcription_only" if transport == "live_transcribe_pcm" else self.audio_transport_mode if transport == "live_pcm" else "legacy",
                "latencyConfig": {
                    "sampleRateHz": 24_000,
                    "channels": 1,
                    "pcmFormat": "s16le",
                    "responsePauseMs": self.settings.response_pause_ms,
                    "fallbackProvider": self.settings.realtime_fallback_provider,
                } if transport == "live_pcm" else None,
            })
            await self._cache_session_state("connected")
            if self.mode == "general" and self.persistent_conversation:
                self.general_timer_task = asyncio.create_task(self._run_general_session_timer())
            if self.ielts_exam:
                if self.ielts_exam.state.value == "START":
                    await self._start_ielts_exam()
                elif self.ielts_exam.state == IELTSState.FINISHED:
                    await self._persist_ielts_metadata()
                    await self._send_exam_state(ExamTurn(self.ielts_exam.state))
                    await self.websocket.send_json({"type": "exam_finished"})
                else:
                    await self._resume_ielts_exam()
                    await self._persist_ielts_metadata()
                self.exam_timer_task = asyncio.create_task(self._run_exam_timer())
            while True:
                message = await self.websocket.receive()
                if message.get("type") == "websocket.disconnect":
                    break
                if message.get("bytes") is not None:
                    if not await self._ensure_general_session_active():
                        continue
                    if self.live_session:
                        self.live_input_audio.extend(message["bytes"])
                        if len(self.live_input_audio) > self.settings.max_audio_bytes:
                            self.live_input_audio.clear()
                            await self._recover_live_failure()
                            continue
                        try:
                            await self.live_session.send_audio(message["bytes"])
                        except Exception:
                            logger.exception("Gemini Live input send failed")
                            metrics.increment("realtime.live.failures")
                            await self._recover_live_failure()
                    elif self.live_failed:
                        # Ignore frames from a client that has not received the
                        # legacy transport switch yet.
                        continue
                    else:
                        self.audio_buffer.extend(message["bytes"])
                        if len(self.audio_buffer) > self.settings.max_audio_bytes:
                            await self._send_error("Audio utterance is too large")
                            self.audio_buffer.clear()
                elif message.get("text") is not None:
                    await self._handle_event(json.loads(message["text"]))
        except WebSocketDisconnect:
            logger.info("Conversation disconnected: %s", self.session.session_id if self.session else "unknown")
        except Exception:
            logger.exception("Realtime conversation failed")
            await self._send_error("The conversation could not be completed")
        finally:
            disconnect_turn_id = self.processing_ielts_turn_id or self.active_exam_turn_id
            if self.ielts_exam and disconnect_turn_id:
                logger.info("IELTS_TURN_EVENT turn_id=%s event=websocket_disconnect processing=%s", disconnect_turn_id, bool(self.processing_task and not self.processing_task.done()))
            await self._cancel_processing(send_event=False)
            self.audio_buffer.clear()
            self.live_transcript = ""
            self.live_response_text = ""
            self.live_input_audio.clear()
            self.live_audio_open = False
            self.buffered_live_audio_chunks.clear()
            if self.exam_timer_task:
                self.exam_timer_task.cancel()
                await asyncio.gather(self.exam_timer_task, return_exceptions=True)
            if self.live_receiver_task:
                self.live_receiver_task.cancel()
                await asyncio.gather(self.live_receiver_task, return_exceptions=True)
            if self.live_session:
                await self.live_session.close()
            await self._cache_session_state("disconnected", delete=True)
            if self.session:
                self.session_manager.remove(self.session.session_id)
                self.session = None

    async def _run_general_session_timer(self) -> None:
        if self.mode != "general":
            return
        remaining = general_remaining_since(self.general_started_at)
        if remaining:
            await asyncio.sleep(remaining)
        await self._expire_general_session()

    async def _ensure_general_session_active(self) -> bool:
        if self.mode != "general":
            return True
        if self.general_session_expired:
            return False
        if general_elapsed_since(self.general_started_at) >= MAX_GENERAL_SESSION_SECONDS:
            await self._expire_general_session()
            return False
        return True

    async def _expire_general_session(self) -> None:
        async with self.general_expiration_lock:
            if self.general_session_expired or self.mode != "general":
                return
            self.general_session_expired = True
            self.audio_buffer.clear()
            self.live_input_audio.clear()
            self.live_transcript = ""
            self.live_response_text = ""
            self.buffered_live_audio_chunks.clear()
            current = asyncio.current_task()
            for task in (self.processing_task, self.live_receiver_task):
                if task and task is not current and not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
            if self.live_session:
                try:
                    await self.live_session.close()
                except Exception:
                    logger.debug("Could not close expired Gemini Live session", exc_info=True)
                self.live_session = None
            if self.persistent_conversation and self.session_factory:
                await finalize_general_conversation(
                    self.session_factory, self.persistent_conversation.id
                )
            try:
                await self.websocket.send_json({
                    "type": "session_ended",
                    "reason": "duration_limit",
                    "durationSeconds": MAX_GENERAL_SESSION_SECONDS,
                })
                await self.websocket.close(code=4412)
            except Exception:
                logger.debug("Could not notify expired conversation socket", exc_info=True)

    async def _handle_event(self, event: dict[str, Any]) -> None:
        if not await self._ensure_general_session_active():
            return
        event_type = event.get("type")
        if event_type == "exam_prompt_retry" and self.ielts_exam:
            prompt_id = event.get("promptId")
            if (isinstance(prompt_id, str) and prompt_id == self.active_exam_prompt_id
                    and self.active_exam_prompt_text):
                if self.ielts_tts:
                    await self._send_ielts_streaming_response(self.active_exam_prompt_text, prompt_id)
                else:
                    await self._send_assistant_response(
                        self.active_exam_prompt_text,
                        self.active_exam_prompt_event or "ready",
                        persist=False,
                        prompt_id_override=prompt_id,
                    )
            return
        if event_type == "audio_start":
            if self.ielts_exam and self.active_exam_prompt_id is not None:
                await self.websocket.send_json({"type": "exam_wait", "message": "Please listen to the examiner's question first."})
                return
            if self.ielts_exam and self.ielts_exam.state not in {
                IELTSState.INTRO, IELTSState.PART_1, IELTSState.LONG_TURN, IELTSState.PART_3,
            }:
                await self.websocket.send_json({"type": "exam_wait", "message": "You can respond when the examiner invites you to speak."})
                return
            if (self.ielts_exam and self.processing_task is not None
                    and not self.processing_task.done()):
                await self.websocket.send_json({"type": "exam_wait", "message": "The previous answer is still being processed."})
                return
            if self.ielts_exam and self.processing_ielts_turn_id is not None:
                await self.websocket.send_json({"type": "exam_wait", "message": "The previous answer is still being processed."})
                return
            await self._cancel_processing(send_event=True)
            self.audio_buffer.clear()
            self.content_type = event.get("contentType", "audio/webm")
            self.recording_exam_position = self.ielts_exam.input_position() if self.ielts_exam else None
            if self.ielts_exam:
                supplied_turn_id = event.get("turnId")
                try:
                    self.active_ielts_turn_id = str(uuid4() if supplied_turn_id is None else UUID(str(supplied_turn_id)))
                except (ValueError, TypeError, AttributeError):
                    self.active_ielts_turn_id = str(uuid4())
                logger.info("IELTS_TURN_EVENT turn_id=%s event=audio_start content_type=%s", self.active_ielts_turn_id, self.content_type.split(";", 1)[0])
            if self.live_session is None:
                self.live_failed = False
            if self.live_session:
                await self.live_session.start_activity()
                await self._cache_session_state("listening")
        elif event_type == "audio_end":
            turn_id = self.active_ielts_turn_id if self.ielts_exam else None
            if self.ielts_exam:
                supplied_turn_id = event.get("turnId")
                if isinstance(supplied_turn_id, str) and supplied_turn_id != turn_id:
                    logger.warning("IELTS_TURN_EVENT turn_id=%s event=turn_id_mismatch", turn_id or "missing")
                logger.info("IELTS_TURN_EVENT turn_id=%s event=audio_end_received audio_bytes=%d content_type=%s client_stop_epoch_ms=%s", turn_id or "missing", len(self.audio_buffer), self.content_type.split(";", 1)[0], event.get("client_stop_epoch_ms", "unavailable"))
            self._start_latency_turn()
            if self.live_session:
                if self.ielts_exam:
                    self.live_exam_expected_state = self.recording_exam_position
                    self.recording_exam_position = None
                    self.processing_ielts_turn_id = turn_id
                self.turn_gemini_started_at = time.perf_counter()
                await self.live_session.end_activity()
                await self._cache_session_state("thinking")
                return
            if self.ielts_exam and self.recording_exam_position is None:
                self.audio_buffer.clear()
                await self.websocket.send_json({"type": "exam_wait", "message": "Start speaking before ending an answer."})
                await self.websocket.send_json({"type": "ready"})
                return
            expected_state = self.recording_exam_position
            self.recording_exam_position = None
            if self.processing_task is None or self.processing_task.done():
                self.processing_ielts_turn_id = turn_id
                self.processing_task = asyncio.create_task(self._process_utterance(expected_state, turn_id=turn_id))
            elif self.ielts_exam:
                self.audio_buffer.clear()
                await self.websocket.send_json({"type": "exam_wait", "message": "The previous answer is still being processed."})
        elif event_type == "close":
            await self.websocket.close()
        elif event_type == "exam_prompt_played" and self.ielts_exam:
            await self._complete_exam_prompt(event.get("promptId"))
        elif event_type == "exam_finish" and self.ielts_exam and self.ielts_exam.state.value == "LONG_TURN":
            async with self.ielts_transition_lock:
                if self.ielts_exam.state != IELTSState.LONG_TURN or self.active_exam_prompt_id is not None:
                    return
                prior_state = self.ielts_exam.serialize()
                turn = self.ielts_exam.finish_long_turn(time.time())
                try:
                    await self._persist_ielts_metadata()
                except Exception:
                    self.ielts_exam = IELTSExamSession.restore(prior_state)
                    raise
            await self._send_exam_state(turn)
            if turn.prompt:
                await self._send_assistant_response(turn.prompt, "exam_finished" if turn.state.value == "FINISHED" else "ready")

    async def _start_live_if_enabled(self) -> bool:
        if self.mode == "ielts":
            try:
                self.live_session = GeminiLiveSession(
                    self.settings,
                    system_instruction="",
                    transcription_only=True,
                )
                await asyncio.wait_for(
                    self.live_session.connect(),
                    timeout=min(self.settings.gemini_timeout_seconds, 8.0),
                )
                self.live_receiver_task = asyncio.create_task(self._receive_live_events())
                return True
            except Exception as error:  # noqa: BLE001 - Use the batch IELTS STT path if Live setup fails.
                self.live_session = None
                logger.warning("Gemini Live IELTS transcription unavailable; using batch transcription: %s", error)
                metrics.increment("realtime.live.ielts_transcription_fallbacks")
                return False
        if self.settings.realtime_provider != "live":
            return False
        try:
            self.live_session = GeminiLiveSession(
                self.settings,
                system_instruction=(
                    "You are a warm, concise English conversation partner for an English-learning app. "
                    "Speak and write ONLY English in every response, even when the user speaks another language. "
                    "If the user uses another language, politely invite them to continue in English. "
                    "Respond naturally in short spoken English and let the user interrupt you."
                ),
            )
            await self.live_session.connect()
            if self.session:
                await self.live_session.restore_context(self.session.messages)
            self.live_receiver_task = asyncio.create_task(self._receive_live_events())
            return True
        except Exception as error:  # noqa: BLE001 - Any Live startup error must enter the legacy fallback.
            self.live_session = None
            logger.warning("Gemini Live unavailable; using %s fallback: %s", self.settings.realtime_fallback_provider, error)
            metrics.increment("realtime.live.fallbacks")
            return False

    async def _receive_live_events(self) -> None:
        assert self.live_session is not None
        try:
            async for payload in self.live_session.receive():
                if not await self._ensure_general_session_active():
                    return
                content = payload.get("serverContent", {})
                input_transcript = content.get("inputTranscription", {}).get("text", "")
                if input_transcript:
                    self.live_transcript += input_transcript
                    if self.ielts_exam:
                        # Gemini Transcribe Live finalizes the manually ended
                        # utterance with inputTranscription; it does not emit
                        # the ordinary model turnComplete event.
                        await self._complete_live_ielts_transcription()
                    else:
                        await self.websocket.send_json({"type": "transcript_delta", "text": input_transcript})
                output_transcript = content.get("outputTranscription", {}).get("text", "")
                if output_transcript:
                    self._mark_first_text()
                    self.live_response_text += output_transcript
                    await self.websocket.send_json({"type": "assistant_delta", "text": output_transcript})
                for part in content.get("modelTurn", {}).get("parts", []):
                    inline = part.get("inlineData") or {}
                    if inline.get("data"):
                        mime_type = inline.get("mimeType", "audio/pcm;rate=24000").lower()
                        if not mime_type.startswith("audio/pcm") or ("rate=" in mime_type and "rate=24000" not in mime_type):
                            logger.error("Unsupported Gemini Live audio format mime_type=%s", mime_type)
                            continue
                        received_at = time.perf_counter()
                        pcm = base64.b64decode(inline["data"], validate=True)
                        if not pcm or len(pcm) % 2:
                            logger.warning("Ignoring malformed Gemini Live PCM chunk bytes=%d", len(pcm))
                            continue
                        self._mark_first_audio(received_at)
                        if self.turn_last_gemini_chunk_at is not None:
                            self.turn_gemini_chunk_intervals_ms.append((received_at - self.turn_last_gemini_chunk_at) * 1000)
                        self.turn_last_gemini_chunk_at = received_at
                        if self.audio_transport_mode == "buffered":
                            self.buffered_live_audio_chunks.append(pcm)
                            continue
                        if not self.live_audio_open:
                            self.live_audio_open = True
                            self.live_audio_chunk_sequence = 0
                            self.live_audio_stream_sequence += 1
                            await self.websocket.send_json({
                                "type": "audio_start",
                                "streamId": self.live_audio_stream_sequence,
                                "streaming": True,
                                "mimeType": "audio/pcm;rate=24000",
                                "sampleRateHz": 24_000,
                                "channels": 1,
                                "pcmFormat": "s16le",
                            })
                        sequence = self.live_audio_chunk_sequence
                        await self.websocket.send_json({"type": "audio_chunk", "streamId": self.live_audio_stream_sequence, "sequence": sequence})
                        await self.websocket.send_bytes(pcm)
                        self._mark_audio_chunk_sent()
                        self.live_audio_chunk_sequence += 1
                if content.get("interrupted"):
                    if self.audio_transport_mode == "buffered":
                        self.buffered_live_audio_chunks.clear()
                    if self.live_audio_open:
                        await self._end_live_audio_stream(interrupted=True)
                    self.live_audio_open = False
                    await self.websocket.send_json({"type": "response_interrupted"})
                if content.get("turnComplete"):
                    self.turn_audio_generation_complete_at = time.perf_counter()
                    if self.ielts_exam:
                        await self._complete_live_ielts_transcription()
                    elif self.audio_transport_mode == "buffered":
                        await self._flush_buffered_live_audio()
                    if not self.ielts_exam:
                        await self._complete_live_turn()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Gemini Live receive loop failed")
            metrics.increment("realtime.live.failures")
            await self._recover_live_failure()
        finally:
            self.buffered_live_audio_chunks.clear()

    async def _recover_live_failure(self) -> None:
        """Drop the failed Live transport and process captured input via legacy."""
        if self.live_failed:
            return
        self.live_failed = True
        live, self.live_session = self.live_session, None
        self.buffered_live_audio_chunks.clear()
        had_audio = bool(self.live_input_audio)
        completed_ielts_audio = bool(self.ielts_exam and self.live_exam_expected_state is not None)
        expected_exam_state = self.live_exam_expected_state
        turn_id = self.processing_ielts_turn_id or self.active_ielts_turn_id
        if self.live_audio_open:
            try:
                await self._end_live_audio_stream(interrupted=True)
            except Exception:
                logger.debug("Unable to close failed Live audio stream", exc_info=True)
        self.live_audio_open = False
        try:
            await self.websocket.send_json({"type": "response_interrupted"})
            if live and hasattr(live, "close"):
                try:
                    await live.close()
                except Exception:
                    logger.debug("Failed Live session close raised during recovery", exc_info=True)
            await self.websocket.send_json({"type": "transport_changed", "transport": "legacy"})
            await self.websocket.send_json({
                "type": "error",
                "message": "Live voice disconnected. Switching to backup voice." if had_audio else "Live voice disconnected. Switching to backup voice; please repeat your last turn.",
            })
        except Exception:
            logger.debug("Could not notify client about Live recovery", exc_info=True)
        pcm = bytes(self.live_input_audio)
        self.live_input_audio.clear()
        self.live_transcript = ""
        self.live_response_text = ""
        if pcm and self.session:
            self.audio_buffer = bytearray(pcm)
            self.content_type = "audio/pcm;rate=16000"
            if completed_ielts_audio:
                self.live_exam_expected_state = None
                self.processing_ielts_turn_id = turn_id
                self.processing_task = asyncio.create_task(
                    self._process_utterance(expected_exam_state, turn_id=turn_id)
                )
            elif self.ielts_exam:
                self.audio_buffer.clear()
            else:
                self.processing_task = asyncio.create_task(self._process_utterance())
        if self.ielts_exam and not completed_ielts_audio:
            self.recording_exam_position = None
            self.live_exam_expected_state = None
            self.active_ielts_turn_id = None

    async def _flush_buffered_live_audio(self) -> None:
        chunks = self.buffered_live_audio_chunks
        self.buffered_live_audio_chunks = []
        if not chunks:
            return
        self.live_audio_open = True
        self.live_audio_chunk_sequence = 0
        self.live_audio_stream_sequence += 1
        stream_id = self.live_audio_stream_sequence
        await self.websocket.send_json({
            "type": "audio_start",
            "streamId": stream_id,
            "streaming": False,
            "buffered": True,
            "mimeType": "audio/pcm;rate=24000",
            "sampleRateHz": 24_000,
            "channels": 1,
            "pcmFormat": "s16le",
        })
        for pcm in chunks:
            sequence = self.live_audio_chunk_sequence
            await self.websocket.send_json({"type": "audio_chunk", "streamId": stream_id, "sequence": sequence})
            await self.websocket.send_bytes(pcm)
            self._mark_audio_chunk_sent()
            self.live_audio_chunk_sequence += 1
        await self._end_live_audio_stream()

    async def _complete_live_turn(self) -> None:
        if not await self._ensure_general_session_active():
            return
        if self.live_audio_open:
            await self._end_live_audio_stream()
        transcript, response = self.live_transcript.strip(), self.live_response_text.strip()
        self.live_transcript = ""
        self.live_response_text = ""
        self.live_input_audio.clear()
        try:
            if transcript:
                await self._persist_message("user", transcript)
                if not await self._ensure_general_session_active():
                    return
                if self.session:
                    self.session.add_message("user", transcript)
                await self.websocket.send_json({"type": "transcript", "text": transcript})
            if response:
                await self._persist_message("assistant", response)
                if not await self._ensure_general_session_active():
                    return
                if self.session:
                    self.session.add_message("assistant", response)
                await self.websocket.send_json({"type": "assistant_text", "text": response})
        except Exception:
            logger.exception("Could not persist completed Live turn")
            await self._send_error("The completed turn could not be saved. Please reconnect before continuing.")
            try:
                await self.websocket.close(code=1011)
            except Exception:
                logger.debug("Could not close socket after Live persistence failure", exc_info=True)
            return
        await self.websocket.send_json({"type": "ready"})
        await self._send_latency_report()
        await self._cache_session_state("ready")

    async def _complete_live_ielts_transcription(self) -> None:
        transcript = self.live_transcript.strip()
        expected_state = self.live_exam_expected_state
        turn_id = self.processing_ielts_turn_id
        if not transcript and expected_state is None and turn_id is None:
            return
        self.live_transcript = ""
        self.live_input_audio.clear()
        self.live_exam_expected_state = None
        if not transcript:
            if turn_id:
                logger.warning("IELTS_TURN_EVENT turn_id=%s event=live_stt_empty", turn_id)
            self.processing_ielts_turn_id = None
            await self.websocket.send_json({"type": "transcript", "text": ""})
            await self.websocket.send_json({"type": "ready"})
            return
        if turn_id:
            logger.info("IELTS_TURN_EVENT turn_id=%s event=live_stt_complete outcome=success transcript_chars=%d", turn_id, len(transcript))
        metrics.increment("realtime.transcription.turns")
        await self._persist_usage("transcription", stt_seconds=0, characters=len(transcript))
        await self.websocket.send_json({"type": "transcript", "text": transcript})
        try:
            await self._handle_ielts_transcript(transcript, expected_state, turn_id=turn_id)
        finally:
            if self.processing_ielts_turn_id == turn_id:
                self.processing_ielts_turn_id = None

    async def _end_live_audio_stream(self, *, interrupted: bool = False) -> None:
        await self.websocket.send_json({
            "type": "audio_end",
            "streamId": self.live_audio_stream_sequence,
            "interrupted": interrupted,
            "chunkCount": self.live_audio_chunk_sequence,
        })
        self.live_audio_open = False

    async def _cache_session_state(self, state: str, *, delete: bool = False) -> None:
        if not self.redis or not self.session:
            return
        key = f"realtime:session:{self.session.session_id}"
        try:
            if delete:
                await self.redis.delete(key)
            else:
                await self.redis.set(key, json.dumps({"state": state, "mode": self.mode}), ex=1800)
        except Exception:
            logger.debug("Redis realtime state unavailable", exc_info=True)

    async def _process_utterance(
        self,
        expected_exam_state: IELTSState | tuple[IELTSState, int, int, int, int] | None = None,
        *,
        turn_id: str | None = None,
    ) -> None:
        if not await self._ensure_general_session_active():
            return
        if not self.audio_buffer or not self.session:
            if turn_id:
                logger.warning("IELTS_TURN_EVENT turn_id=%s event=processing_skipped reason=audio_or_session_missing", turn_id)
                if self.processing_ielts_turn_id == turn_id:
                    self.processing_ielts_turn_id = None
            return
        audio = bytes(self.audio_buffer)
        self.audio_buffer.clear()
        stage_started = time.perf_counter()
        try:
            if turn_id:
                logger.info("IELTS_TURN_EVENT turn_id=%s event=audio_finalized audio_bytes=%d content_type=%s", turn_id, len(audio), self.content_type.split(";", 1)[0])
            await self.websocket.send_json({"type": "processing"})
            stt_started = time.perf_counter()
            if turn_id:
                logger.info("IELTS_TURN_EVENT turn_id=%s event=stt_request_started", turn_id)
            if turn_id and self.ielts_stt:
                transcript = await self.ielts_stt.transcribe(audio, self.content_type, turn_id)
            else:
                transcript = await self.ai_provider.transcribe(audio, self.content_type, **({"turn_id": turn_id} if turn_id else {}))
            if turn_id:
                logger.info("IELTS_TURN_EVENT turn_id=%s event=stt_complete duration_ms=%.2f outcome=%s", turn_id, (time.perf_counter() - stt_started) * 1000, "success")
            if not await self._ensure_general_session_active():
                return
            metrics.increment("realtime.transcription.turns")
            await self._persist_usage("transcription", stt_seconds=0, characters=0)
            if not transcript:
                if turn_id:
                    logger.info("IELTS_TURN_EVENT turn_id=%s event=transcript_empty outcome=ready", turn_id)
                await self.websocket.send_json({"type": "ready"})
                return
            if turn_id:
                logger.info("IELTS_TURN_EVENT turn_id=%s event=transcript_received outcome=success", turn_id)
            await self.websocket.send_json({"type": "transcript", "text": transcript})
            if self.ielts_exam:
                await self._handle_ielts_transcript(transcript, expected_exam_state, turn_id=turn_id)
                return
            if not await self._ensure_general_session_active():
                return
            await self._persist_message("user", transcript)
            if not await self._ensure_general_session_active():
                return
            response_chunks: list[str] = []
            self.turn_gemini_started_at = time.perf_counter()
            async for chunk in self.conversation_engine.reply_stream(self.session, transcript):
                if not await self._ensure_general_session_active():
                    return
                response_chunks.append(chunk)
                self._mark_first_text()
                await self.websocket.send_json({"type": "assistant_delta", "text": chunk})
            response_text = self.session.last_assistant_response
            if not response_text:
                response_text = "".join(response_chunks).strip()
            await self._persist_usage(
                "llm",
                input_tokens=max(1, len(transcript) // 4),
                output_tokens=max(1, len(response_text) // 4),
            )
            if not await self._ensure_general_session_active():
                return
            await self._send_assistant_response(
                response_text,
                "conversation_ending" if self.session.ending_detected else "ready",
            )
        except asyncio.CancelledError:
            if turn_id:
                logger.info("IELTS_TURN_EVENT turn_id=%s event=cancelled stage=processing", turn_id)
            logger.info("Conversation turn interrupted")
            raise
        except GeminiProviderError as error:
            if turn_id:
                logger.warning("IELTS_TURN_EVENT turn_id=%s event=stt_or_provider_failure stage=processing http_status=%s exception_category=%s", turn_id, error.status_code if error.status_code is not None else "none", type(error).__name__)
            logger.warning("Gemini provider error (%s): %s", error.status_code, error)
            await self._send_error(str(error))
        except Exception as error:
            if turn_id:
                logger.error("IELTS_TURN_EVENT turn_id=%s event=processing_failure exception_category=%s", turn_id, type(error).__name__)
            else:
                logger.exception("Failed to process utterance")
            await self._send_error("The conversation could not be completed. Please try again.")
        finally:
            if turn_id:
                logger.info("IELTS_TURN_EVENT turn_id=%s event=turn_processing_finished duration_ms=%.2f", turn_id, (time.perf_counter() - stage_started) * 1000)
            if self.processing_ielts_turn_id == turn_id:
                self.processing_ielts_turn_id = None

    async def _start_ielts_exam(self) -> None:
        assert self.ielts_exam is not None
        turn = self.ielts_exam.start(time.time())
        await self._persist_ielts_metadata()
        await self._send_exam_state(turn)
        await self._send_assistant_response(turn.prompt or "", "ready")

    async def _resume_ielts_exam(self) -> None:
        exam = self.ielts_exam
        assert exam is not None
        # A connection may return after either Part 2 deadline. Catch up under
        # the transition lock before replaying any examiner prompt.
        async with self.ielts_transition_lock:
            now = time.time()
            while (exam.state in {IELTSState.PREPARATION, IELTSState.LONG_TURN}
                   and exam.deadline_at is not None and now >= exam.deadline_at):
                prior_state = exam.serialize()
                turn = exam.tick(now)
                if turn is None:
                    break
                try:
                    await self._persist_ielts_metadata()
                except Exception:
                    self.ielts_exam = IELTSExamSession.restore(prior_state)
                    raise
        await self._send_exam_state(ExamTurn(exam.state, deadline_at=exam.deadline_at))
        if exam.state == IELTSState.FINISHED:
            await self._send_assistant_response(
                "Thank you. That is the end of the speaking test.", "exam_finished", persist=False
            )
            return
        if exam.state == IELTSState.PART_2:
            self.part2_preparation_pending = True
            await self._send_assistant_response(self._saved_resume_prompt(exam._cue_card_prompt()), "ready", persist=False)
            return
        if exam.state == IELTSState.PREPARATION:
            await self._send_assistant_response(self._saved_resume_prompt(exam._cue_card_prompt()), "ready", persist=False)
            return
        if exam.state == IELTSState.LONG_TURN:
            await self._send_assistant_response(
                "Your speaking time is underway. Please continue with your task card response when you are ready.",
                "ready",
                persist=False,
            )
            return
        if exam.state in {IELTSState.INTRO, IELTSState.PART_1, IELTSState.PART_3}:
            await self._send_assistant_response(self._saved_resume_prompt(self._current_prompt()), "ready", persist=False)
            return
        await self.websocket.send_json({"type": "ready"})

    def _saved_resume_prompt(self, current_prompt: str) -> str:
        """Keep the already displayed examiner wording stable across reconnects."""
        if not self.persistent_conversation or not current_prompt:
            return current_prompt
        for message in reversed(self.persistent_conversation.messages):
            if message.role == "assistant":
                if current_prompt in message.text:
                    return message.text
                break
        return current_prompt

    async def _handle_ielts_transcript(
        self,
        transcript: str,
        expected_state: IELTSState | tuple[IELTSState, int, int, int, int] | None = None,
        *,
        turn_id: str | None = None,
    ) -> None:
        assert self.ielts_exam is not None
        async with self.ielts_transition_lock:
            expected_position_mismatch = (
                isinstance(expected_state, tuple)
                and expected_state != self.ielts_exam.input_position()
            )
            expected_state_mismatch = (
                isinstance(expected_state, IELTSState)
                and expected_state != self.ielts_exam.state
            )
            if expected_position_mismatch or expected_state_mismatch:
                rejection = "This answer belongs to an earlier exam phase"
                turn = None
            else:
                prior_state = self.ielts_exam.serialize()
                try:
                    prior_exam_state = self.ielts_exam.state.value
                    persistence_started = time.perf_counter()
                    turn = self.ielts_exam.handle_candidate(transcript, time.time())
                    await self._persist_ielts_answer(transcript)
                    if turn_id:
                        logger.info("IELTS_TURN_EVENT turn_id=%s event=answer_persisted duration_ms=%.2f outcome=success prior_state=%s next_state=%s", turn_id, (time.perf_counter() - persistence_started) * 1000, prior_exam_state, self.ielts_exam.state.value)
                except InvalidExamTransition as error:
                    rejection = str(error)
                    turn = None
                except Exception as error:
                    self.ielts_exam = IELTSExamSession.restore(prior_state)
                    if turn_id:
                        logger.error("IELTS_TURN_EVENT turn_id=%s event=answer_persistence_failed exception_category=%s", turn_id, type(error).__name__)
                    raise
        if turn is None:
            if turn_id:
                logger.info("IELTS_TURN_EVENT turn_id=%s event=transcript_rejected outcome=rejected", turn_id)
            logger.info("IELTS transition rejected state=%s reason=%s", self.ielts_exam.state, rejection)
            await self.websocket.send_json({"type": "exam_wait", "message": rejection})
            await self.websocket.send_json({"type": "ready"})
            return
        await self._send_exam_state(turn)
        if turn.transition == self.ielts_exam.state.PREPARATION:
            self.part2_preparation_pending = True
        if turn.prompt:
            final_event = "exam_finished" if turn.state.value == "FINISHED" else "ready"
            if turn_id:
                logger.info("IELTS_TURN_EVENT turn_id=%s event=examiner_response_started", turn_id)
            await self._send_assistant_response(turn.prompt, final_event)
            if turn_id:
                logger.info("IELTS_TURN_EVENT turn_id=%s event=examiner_response_sent", turn_id)

    async def _run_exam_timer(self) -> None:
        while self.ielts_exam and self.ielts_exam.state.value != "FINISHED":
            await asyncio.sleep(0.25)
            async with self.ielts_transition_lock:
                if not self.ielts_exam or self.ielts_exam.state == IELTSState.FINISHED:
                    return
                prior_state = self.ielts_exam.serialize()
                turn = self.ielts_exam.tick(time.time())
                if turn:
                    try:
                        await self._persist_ielts_metadata()
                    except Exception:
                        self.ielts_exam = IELTSExamSession.restore(prior_state)
                        logger.exception("Could not persist IELTS timer transition; will retry")
                        turn = None
            if not turn:
                continue
            await self._send_exam_state(turn)
            if turn.prompt:
                final_event = "exam_finished" if turn.state == IELTSState.FINISHED else "ready"
                await self._send_assistant_response(turn.prompt, final_event)
            else:
                await self.websocket.send_json({"type": "ready"})

    async def _send_exam_state(self, turn: Any) -> None:
        deadline = turn.deadline_at
        await self.websocket.send_json({
            "type": "exam_state",
            "state": turn.state.value,
            "deadlineAt": int(deadline * 1000) if deadline else None,
            "remainingSeconds": max(0, int(deadline - time.time())) if deadline else None,
            "part": ({"PART_1": 1, "PART_2": 2, "PREPARATION": 2, "LONG_TURN": 2, "PART_3": 3}.get(turn.state.value)),
            "questionPosition": (self.ielts_exam.part1_index + 1 if turn.state.value == "PART_1" else self.ielts_exam.part3_index + 1 if turn.state.value == "PART_3" else None),
            "questionCount": (self.ielts_exam.config.part1_questions if turn.state.value == "PART_1" else self.ielts_exam.config.part3_questions if turn.state.value == "PART_3" else None),
            "cueCard": self.ielts_exam.cue_card if turn.state in {IELTSState.PART_2, IELTSState.PREPARATION, IELTSState.LONG_TURN} else None,
        })

    async def _complete_exam_prompt(self, prompt_id: Any) -> None:
        if (not isinstance(prompt_id, str) or prompt_id != self.active_exam_prompt_id
                or self.ielts_exam is None):
            return
        if self.active_exam_turn_id:
            logger.info("IELTS_TURN_EVENT turn_id=%s event=examiner_playback_acknowledged", self.active_exam_turn_id)
        self.active_exam_prompt_id = None
        self.active_exam_turn_id = None
        self.active_exam_prompt_text = None
        final_event = self.active_exam_prompt_event
        self.active_exam_prompt_event = None
        if final_event == "exam_finished":
            await self.websocket.send_json({"type": "exam_finished"})
            return
        if self.part2_preparation_pending and self.ielts_exam.state == IELTSState.PART_2:
            async with self.ielts_transition_lock:
                if not self.part2_preparation_pending or self.ielts_exam.state != IELTSState.PART_2:
                    await self.websocket.send_json({"type": "ready"})
                    return
                prior_state = self.ielts_exam.serialize()
                preparation = self.ielts_exam.advance_after_prompt(time.time())
                try:
                    await self._persist_ielts_metadata()
                except Exception:
                    self.ielts_exam = IELTSExamSession.restore(prior_state)
                    self.active_exam_prompt_id = prompt_id
                    raise
                self.part2_preparation_pending = False
            await self._send_exam_state(preparation)
        await self.websocket.send_json({"type": "ready"})

    async def _send_assistant_response(
        self,
        response_text: str,
        final_event: str,
        *,
        persist: bool = True,
        prompt_id_override: str | None = None,
    ) -> None:
        if not await self._ensure_general_session_active():
            return
        prompt_id = prompt_id_override
        if self.ielts_exam and final_event in {"ready", "exam_finished"}:
            prompt_id = prompt_id or uuid4().hex
            self.active_exam_prompt_id = prompt_id
            self.active_exam_turn_id = self.processing_ielts_turn_id
            self.active_exam_prompt_event = final_event
            self.active_exam_prompt_text = response_text
        await self.websocket.send_json({
            "type": "assistant_text", "text": response_text,
            **({"promptId": prompt_id} if prompt_id is not None else {}),
        })
        if persist:
            await self._persist_message("assistant", response_text)
        if self.voice_mode == "browser":
            logger.info("Using browser speech for assistant response chars=%d", len(response_text))
            await self.websocket.send_json({
                "type": "voice_mode", "mode": "browser",
                **({"promptId": prompt_id} if prompt_id is not None else {}),
            })
            if prompt_id is None:
                await self.websocket.send_json({"type": final_event})
            return
        response_pause_ms = (
            self.settings.ielts_response_pause_ms
            if self.ielts_exam is not None
            else self.settings.response_pause_ms
        )
        if response_pause_ms:
            await asyncio.sleep(response_pause_ms / 1000)
        if prompt_id is not None and self.ielts_tts is not None:
            await self._send_ielts_streaming_response(response_text, prompt_id)
            return
        audio_chunks: list[bytes] = []
        try:
            self.turn_synthesis_started_at = time.perf_counter()
            tts_turn_id = self.processing_ielts_turn_id or self.active_exam_turn_id
            if tts_turn_id:
                logger.info("IELTS_TURN_EVENT turn_id=%s event=tts_started mode=buffered", tts_turn_id)
            async for chunk in self.ai_provider.synthesize(response_text):
                self._mark_first_audio()
                audio_chunks.append(chunk)
                tts_turn_id = self.processing_ielts_turn_id or self.active_exam_turn_id
                if tts_turn_id:
                    logger.info("IELTS_TURN_EVENT turn_id=%s event=tts_chunk_generated audio_bytes=%d", tts_turn_id, len(chunk))
                else:
                    logger.info("TTS chunk generated bytes=%d", len(chunk))
        except GeminiProviderError as error:
            tts_turn_id = self.processing_ielts_turn_id or self.active_exam_turn_id
            if tts_turn_id:
                logger.warning("IELTS_TURN_EVENT turn_id=%s event=tts_failed exception_category=%s http_status=%s", tts_turn_id, type(error).__name__, error.status_code if error.status_code is not None else "none")
            else:
                logger.warning("Gemini TTS error (%s): %s", error.status_code, error)
            await self.websocket.send_json({"type": "voice_error", "message": "Gemini voice is unavailable right now."})
            if prompt_id is not None:
                await self.websocket.send_json({"type": "exam_prompt_fallback", "promptId": prompt_id})
            else:
                await self.websocket.send_json({"type": final_event})
            return
        except Exception as error:
            tts_turn_id = self.processing_ielts_turn_id or self.active_exam_turn_id
            if tts_turn_id:
                logger.error("IELTS_TURN_EVENT turn_id=%s event=tts_failed exception_category=%s", tts_turn_id, type(error).__name__)
            else:
                logger.exception("Gemini TTS failed")
            await self.websocket.send_json({"type": "voice_error", "message": "Voice playback is unavailable right now."})
            if prompt_id is not None:
                await self.websocket.send_json({"type": "exam_prompt_fallback", "promptId": prompt_id})
            else:
                await self.websocket.send_json({"type": final_event})
            return
        audio_size = sum(len(chunk) for chunk in audio_chunks)
        await self._persist_usage("tts", characters=len(response_text))
        tts_turn_id = self.processing_ielts_turn_id or self.active_exam_turn_id
        if tts_turn_id:
            logger.info("IELTS_TURN_EVENT turn_id=%s event=tts_audio_sending chunks=%d audio_bytes=%d content_type=audio/wav", tts_turn_id, len(audio_chunks), audio_size)
        else:
            logger.info("Sending assistant audio chunks=%d bytes=%d content_type=audio/wav", len(audio_chunks), audio_size)
        await self.websocket.send_json({
            "type": "audio_start", "mimeType": "audio/wav", "contentType": "audio/wav",
            **({"promptId": prompt_id} if prompt_id is not None else {}),
        })
        for chunk in audio_chunks:
            await self.websocket.send_bytes(chunk)
        self._mark_audio_sent()
        await self.websocket.send_json({"type": "audio_end", **({"promptId": prompt_id} if prompt_id is not None else {})})
        tts_turn_id = self.processing_ielts_turn_id or self.active_exam_turn_id
        if tts_turn_id:
            logger.info("IELTS_TURN_EVENT turn_id=%s event=tts_complete mode=buffered duration_ms=%.2f audio_bytes=%d chunks=%d outcome=success", tts_turn_id, (time.perf_counter() - self.turn_synthesis_started_at) * 1000, audio_size, len(audio_chunks))
        await self._send_latency_report()
        if prompt_id is None:
            await self.websocket.send_json({"type": final_event})

    async def _send_ielts_streaming_response(self, response_text: str, prompt_id: str) -> None:
        if self.ielts_tts is None or prompt_id != self.active_exam_prompt_id:
            return
        async with self.ielts_tts_lock:
            if prompt_id != self.active_exam_prompt_id:
                return
            if self.turn_started_at is None:
                self._start_latency_turn()
            self.ielts_audio_stream_sequence += 1
            stream_id = self.ielts_audio_stream_sequence
            sequence = 0
            started = False
            total_bytes = 0
            self.turn_synthesis_started_at = time.perf_counter()
            tts_turn_id = self.processing_ielts_turn_id or self.active_exam_turn_id
            if tts_turn_id:
                logger.info("IELTS_TURN_EVENT turn_id=%s event=tts_started mode=streaming", tts_turn_id)
            try:
                async for chunk in self.ielts_tts.stream(response_text):
                    if prompt_id != self.active_exam_prompt_id:
                        return
                    if not started:
                        self._mark_first_audio()
                        await self.websocket.send_json({
                            "type": "audio_start", "mimeType": "audio/pcm;rate=24000",
                            "contentType": "audio/pcm;rate=24000", "streaming": True,
                            "streamId": stream_id, "sampleRateHz": 24000, "channels": 1,
                            "pcmFormat": "s16le", "promptId": prompt_id,
                        })
                        started = True
                    await self.websocket.send_json({
                        "type": "audio_chunk", "streamId": stream_id,
                        "sequence": sequence, "promptId": prompt_id,
                    })
                    await self.websocket.send_bytes(chunk)
                    self._mark_audio_chunk_sent()
                    sequence += 1
                    total_bytes += len(chunk)
                self.turn_audio_generation_complete_at = time.perf_counter()
                if not started or total_bytes == 0:
                    raise IELTSStreamingTTSError("Gemini TTS returned no playable audio")
            except asyncio.CancelledError:
                raise
            except WebSocketDisconnect:
                raise
            except Exception as error:
                tts_turn_id = self.processing_ielts_turn_id or self.active_exam_turn_id
                if tts_turn_id:
                    logger.warning("IELTS_TURN_EVENT turn_id=%s event=tts_failed exception_category=%s", tts_turn_id, type(error).__name__)
                logger.warning("IELTS streaming TTS failed turn_id=%s prompt=%s error_type=%s", tts_turn_id or "unavailable", prompt_id, type(error).__name__)
                if started:
                    try:
                        await self.websocket.send_json({
                            "type": "audio_end", "streamId": stream_id,
                            "chunkCount": sequence, "interrupted": True, "promptId": prompt_id,
                        })
                    except Exception:
                        pass
                await self.websocket.send_json({
                    "type": "exam_prompt_audio_error", "promptId": prompt_id,
                    "message": "Examiner audio could not be played. Retry the audio to continue.",
                })
                return

            # The client needs this as soon as all generated PCM has been sent;
            # it drains queued sources before acknowledging the prompt.
            await self.websocket.send_json({
                "type": "audio_end", "streamId": stream_id,
                "chunkCount": sequence, "promptId": prompt_id,
            })
            if tts_turn_id:
                logger.info("IELTS_TURN_EVENT turn_id=%s event=tts_complete duration_ms=%.2f audio_bytes=%d chunks=%d outcome=success", tts_turn_id, (time.perf_counter() - self.turn_synthesis_started_at) * 1000, total_bytes, sequence)
            self._schedule_ielts_tts_usage_persistence(response_text, prompt_id)
            try:
                await self._send_latency_report()
            except WebSocketDisconnect:
                raise
            except Exception as error:
                logger.warning("IELTS latency report failed prompt=%s error_type=%s", prompt_id, type(error).__name__)

    def _schedule_ielts_tts_usage_persistence(self, response_text: str, prompt_id: str) -> None:
        task = asyncio.create_task(self._persist_ielts_tts_usage(response_text, prompt_id))
        self.ielts_tts_usage_tasks.add(task)
        task.add_done_callback(self.ielts_tts_usage_tasks.discard)

    async def _persist_ielts_tts_usage(self, response_text: str, prompt_id: str) -> None:
        try:
            await self._persist_usage("tts", characters=len(response_text))
        except asyncio.CancelledError:
            raise
        except Exception as error:
            logger.warning("IELTS TTS usage persistence failed prompt=%s error_type=%s", prompt_id, type(error).__name__)

    def _start_latency_turn(self) -> None:
        self.turn_started_at = time.perf_counter()
        self.turn_started_wall = time.time()
        self.turn_first_text_at = None
        self.turn_first_audio_at = None
        self.turn_first_audio_sent_at = None
        self.turn_audio_sent_at = None
        self.turn_audio_generation_complete_at = None
        self.turn_last_chunk_sent_at = None
        self.turn_chunk_intervals_ms = []
        self.turn_last_gemini_chunk_at = None
        self.turn_gemini_chunk_intervals_ms = []
        self.turn_gemini_started_at = None
        self.turn_synthesis_started_at = None
        logger.info("realtime.latency event=turn_finalized ts=%.6f", self.turn_started_wall)

    def _mark_first_text(self) -> None:
        if self.turn_started_at is not None and self.turn_first_text_at is None:
            self.turn_first_text_at = time.perf_counter()
            logger.info("realtime.latency event=first_text elapsed_ms=%.2f", (self.turn_first_text_at - self.turn_started_at) * 1000)

    def _mark_first_audio(self, received_at: float | None = None) -> None:
        if self.turn_started_at is not None and self.turn_first_audio_at is None:
            self.turn_first_audio_at = received_at if received_at is not None else time.perf_counter()
            logger.info("realtime.latency event=first_audio_backend elapsed_ms=%.2f", (self.turn_first_audio_at - self.turn_started_at) * 1000)

    def _mark_audio_chunk_sent(self) -> None:
        sent_at = time.perf_counter()
        if self.turn_first_audio_sent_at is None:
            self.turn_first_audio_sent_at = sent_at
            if self.turn_started_at is not None:
                logger.info("realtime.latency event=first_audio_chunk_sent elapsed_ms=%.2f", (sent_at - self.turn_started_at) * 1000)
        if self.turn_last_chunk_sent_at is not None:
            interval_ms = (sent_at - self.turn_last_chunk_sent_at) * 1000
            self.turn_chunk_intervals_ms.append(interval_ms)
            logger.info("realtime.latency event=audio_chunk_interval ms=%.2f", interval_ms)
        self.turn_last_chunk_sent_at = sent_at
        self.turn_audio_sent_at = sent_at

    def _mark_audio_sent(self) -> None:
        self.turn_audio_sent_at = time.perf_counter()

    async def _send_latency_report(self) -> None:
        if self.turn_started_at is None:
            return
        now = time.perf_counter()
        report = {
            "type": "latency_metrics",
            "endOfSpeechToTextMs": round((self.turn_first_text_at - self.turn_started_at) * 1000, 1) if self.turn_first_text_at else None,
            "endOfSpeechToFirstAudioMs": round((self.turn_first_audio_at - self.turn_started_at) * 1000, 1) if self.turn_first_audio_at else None,
            "endOfSpeechToFirstAudioSentMs": round((self.turn_first_audio_sent_at - self.turn_started_at) * 1000, 1) if self.turn_first_audio_sent_at else None,
            "audioGenerationCompleteMs": round((self.turn_audio_generation_complete_at - self.turn_started_at) * 1000, 1) if self.turn_audio_generation_complete_at else None,
            "firstGeminiAudioToGenerationCompleteMs": round((self.turn_audio_generation_complete_at - self.turn_first_audio_at) * 1000, 1) if self.turn_audio_generation_complete_at and self.turn_first_audio_at else None,
            "geminiFirstChunkToBackendFirstSendMs": round((self.turn_first_audio_sent_at - self.turn_first_audio_at) * 1000, 1) if self.turn_first_audio_sent_at and self.turn_first_audio_at else None,
            "lastAudioSendToGenerationCompleteMs": round((self.turn_audio_generation_complete_at - self.turn_audio_sent_at) * 1000, 1) if self.turn_audio_sent_at and self.turn_audio_generation_complete_at else None,
            "backendChunkIntervalsMs": self.turn_chunk_intervals_ms,
            "backendChunkIntervalStatsMs": self._duration_stats(self.turn_chunk_intervals_ms),
            "geminiAudioChunkIntervalsMs": [round(value, 2) for value in self.turn_gemini_chunk_intervals_ms],
            "geminiAudioChunkIntervalStatsMs": self._duration_stats(self.turn_gemini_chunk_intervals_ms),
            "geminiRequestToFirstTextMs": round((self.turn_first_text_at - self.turn_gemini_started_at) * 1000, 1) if self.turn_first_text_at and self.turn_gemini_started_at else None,
            "ttsRequestToFirstAudioMs": round((self.turn_first_audio_at - self.turn_synthesis_started_at) * 1000, 1) if self.turn_first_audio_at and self.turn_synthesis_started_at else None,
            "endOfSpeechToBackendDeliveryMs": round((self.turn_audio_sent_at - self.turn_started_at) * 1000, 1) if self.turn_audio_sent_at else None,
            "backendAudioDeliveryMs": round((self.turn_audio_sent_at - self.turn_first_audio_at) * 1000, 1) if self.turn_audio_sent_at and self.turn_first_audio_at else None,
            "endOfSpeechToBackendCompleteMs": round((now - self.turn_started_at) * 1000, 1),
            "serverTimestamp": time.time(),
        }
        logger.info("realtime.latency summary=%s", json.dumps(report, separators=(",", ":")))
        for key, metric_name in (("endOfSpeechToTextMs", "realtime.latency.ttft"), ("endOfSpeechToFirstAudioMs", "realtime.latency.first_audio"), ("endOfSpeechToFirstAudioSentMs", "realtime.latency.first_audio_sent"), ("endOfSpeechToBackendDeliveryMs", "realtime.latency.backend_delivery"), ("endOfSpeechToBackendCompleteMs", "realtime.latency.backend_complete")):
            value = report[key]
            if value is not None:
                metrics.observe(metric_name, value / 1000)
        await self.websocket.send_json(report)
        self.turn_started_at = None

    @staticmethod
    def _duration_stats(values: list[float]) -> dict[str, float | int | None]:
        if not values:
            return {"count": 0, "average": None, "minimum": None, "maximum": None, "p50": None, "p95": None}
        ordered = sorted(values)
        return {
            "count": len(ordered),
            "average": round(sum(ordered) / len(ordered), 2),
            "minimum": round(ordered[0], 2),
            "maximum": round(ordered[-1], 2),
            "p50": round(ordered[max(0, (len(ordered) + 1) // 2 - 1)], 2),
            "p95": round(ordered[max(0, int(0.95 * len(ordered) + 0.999999) - 1)], 2),
        }

    async def _persist_ielts_metadata(self) -> None:
        if not self.persistent_conversation or not self.session_factory or not self.ielts_exam:
            return
        async with self.session_factory() as session:
            conversation = await session.get(Conversation, self.persistent_conversation.id)
            if conversation:
                conversation.mode = "ielts"
                conversation.exam_state = self.ielts_exam.serialize()
                if self.ielts_exam.state.value == "FINISHED":
                    conversation.ended_at = conversation.ended_at or datetime.now(UTC)
                    conversation.summary = "IELTS Speaking session completed."
                    conversation.feedback = {"exam": self.ielts_exam.metadata(), "completed": True}
                await session.commit()

    async def _persist_ielts_answer(self, text: str) -> None:
        """Commit the accepted answer and resulting state together for reconnect safety."""
        if not self.persistent_conversation or not self.session_factory or not self.ielts_exam:
            return
        async with self.session_factory() as session:
            conversation = await session.get(Conversation, self.persistent_conversation.id)
            if conversation:
                session.add(Message(conversation_id=conversation.id, role="user", text=text, sequence=self.message_sequence))
                conversation.exam_state = self.ielts_exam.serialize()
                if self.ielts_exam.state == IELTSState.FINISHED:
                    conversation.ended_at = conversation.ended_at or datetime.now(UTC)
                    conversation.summary = "IELTS Speaking session completed."
                    conversation.feedback = {"exam": self.ielts_exam.metadata(), "completed": True}
                await session.commit()
                self.message_sequence += 1

    def _current_prompt(self) -> str:
        exam = self.ielts_exam
        assert exam is not None
        if exam.state == exam.state.INTRO:
            return exam.INTRO_PROMPTS[min(exam.intro_index, len(exam.INTRO_PROMPTS) - 1)]
        if exam.state == exam.state.PART_1:
            return exam._part1_question()
        if exam.state == exam.state.PART_2:
            return exam._cue_card_prompt()
        if exam.state == exam.state.PART_3:
            return exam._part3_question()
        return ""

    async def _send_error(self, message: str) -> None:
        try:
            await self.websocket.send_json({"type": "error", "message": message})
        except Exception:
            logger.debug("Could not send websocket error", exc_info=True)

    async def _persist_message(self, role: str, text: str) -> bool:
        if not await self._ensure_general_session_active():
            return False
        if not self.persistent_conversation or not self.session_factory:
            return True
        async with self.session_factory() as session:
            if not await self._ensure_general_session_active():
                return False
            session.add(Message(
                conversation_id=self.persistent_conversation.id,
                role=role,
                text=text,
                sequence=self.message_sequence,
            ))
            await session.commit()
            self.message_sequence += 1
        return True

    async def _persist_usage(self, operation: str, *, input_tokens: int = 0, output_tokens: int = 0, characters: int = 0, stt_seconds: int = 0) -> None:
        if not await self._ensure_general_session_active():
            return
        if not self.persistent_conversation or not self.session_factory:
            return
        estimate = cost_estimate(
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            tts_characters=characters if operation == "tts" else 0,
            stt_seconds=stt_seconds,
        )
        async with self.session_factory() as session:
            if not await self._ensure_general_session_active():
                return
            session.add(UsageRecord(
                user_id=self.persistent_conversation.user_id,
                conversation_id=self.persistent_conversation.id,
                operation=operation,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                characters=characters,
                audio_seconds=stt_seconds,
                cost_usd=estimate["total_usd"],
            ))
            await session.commit()

    async def _cancel_processing(self, send_event: bool) -> None:
        task = self.processing_task
        if task is None or task.done():
            return
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        self.processing_task = None
        if send_event:
            if self.live_audio_open:
                self.live_audio_open = False
                await self.websocket.send_json({"type": "audio_end"})
            await self.websocket.send_json({"type": "response_interrupted"})
