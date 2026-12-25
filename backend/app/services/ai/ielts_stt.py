"""IELTS-only transcription instrumentation around the existing Gemini request contract."""

import asyncio
import base64
import logging
import time

import httpx

from app.core.config import Settings
from app.core.observability import elapsed, metrics
from app.services.ai.providers import GeminiProvider, GeminiProviderError

logger = logging.getLogger(__name__)


class IELTSInstrumentedSTT:
    """Perform the same Gemini STT request while emitting IELTS-correlated timings."""

    def __init__(self, settings: Settings, provider: GeminiProvider) -> None:
        self.settings = settings
        self.provider = provider

    async def transcribe(self, audio: bytes, content_type: str, turn_id: str) -> str:
        normalized_type = content_type.strip().lower() or "audio/webm"
        mime_type = "audio/pcm;rate=16000" if normalized_type.startswith("audio/pcm") else normalized_type.split(";", 1)[0]
        logger.info("IELTS_STT_REQUEST turn_id=%s audio_bytes=%d content_type=%s", turn_id, len(audio), mime_type)
        metrics.increment("gemini.transcription.requests")
        payload = {
            "contents": [{
                "role": "user",
                "parts": [
                    {"text": "Transcribe this audio exactly. Return only the spoken words."},
                    {"inline_data": {"mime_type": mime_type, "data": base64.b64encode(audio).decode("ascii")}},
                ],
            }],
        }
        response = await self._generate(payload, turn_id, len(audio), mime_type)
        processing_started = time.perf_counter()
        parts = response.get("candidates", [{}])[0].get("content", {}).get("parts", [])
        transcript = " ".join(
            text.strip()
            for part in parts
            if isinstance(text := (
                part.get("text")
                or (part.get("audioTranscription") or {}).get("text")
            ), str)
            and text.strip()
        ).strip()
        logger.info("IELTS_STT_RESPONSE turn_id=%s outcome=success processing_ms=%.2f", turn_id, (time.perf_counter() - processing_started) * 1000)
        return transcript

    async def _generate(self, payload: dict, turn_id: str, audio_bytes: int, content_type: str) -> dict:
        total_attempts = self.settings.gemini_max_retries + 1
        model = self.settings.gemini_transcribe_model
        for attempt in range(total_attempts):
            started = time.perf_counter()
            trace_times: dict[str, float] = {}

            async def trace(event_name: str, _info: dict[str, object], times: dict[str, float] = trace_times) -> None:
                now = time.perf_counter()
                if event_name.endswith("send_request_body.started"):
                    times["upload_started"] = now
                elif event_name.endswith("send_request_body.complete"):
                    times["upload_complete"] = now
                elif event_name.endswith("receive_response_headers.started"):
                    times["headers_started"] = now
                elif event_name.endswith("receive_response_headers.complete"):
                    times["headers_complete"] = now
                elif event_name.endswith("receive_response_body.started"):
                    times["body_started"] = now
                elif event_name.endswith("receive_response_body.complete"):
                    times["body_complete"] = now

            status_code: int | None = None
            try:
                async with httpx.AsyncClient(timeout=self.settings.gemini_timeout_seconds) as client:
                    response = await client.post(
                        self.provider._url(model),
                        headers={"x-goog-api-key": self.settings.gemini_api_key},
                        json=payload,
                        extensions={"trace": trace},
                    )
                status_code = response.status_code
                metrics.increment("gemini.generate.requests")
                metrics.observe("gemini.generate.latency", elapsed(started))
                if (status_code == 429 or status_code in {500, 502, 503, 504}) and attempt < self.settings.gemini_max_retries:
                    backoff = min(2 ** attempt, 8)
                    self._log_attempt(turn_id, attempt, total_attempts, started, "retry", None, status_code, backoff, audio_bytes, content_type, trace_times)
                    metrics.increment("gemini.generate.retries")
                    await asyncio.sleep(backoff)
                    continue
                if not response.is_success:
                    logger.error("Gemini API error turn_id=%s status=%d", turn_id, status_code)
                    if status_code == 429:
                        raise GeminiProviderError("Gemini rate limit reached. Please wait and try again.", 429)
                    if status_code in {500, 502, 503, 504}:
                        raise GeminiProviderError("Gemini is temporarily unavailable. Please try again.", status_code)
                    raise GeminiProviderError("Gemini rejected the request. Check the selected model and API key configuration.", status_code)
                parse_started = time.perf_counter()
                result = response.json()
                logger.info("IELTS_STT_RESPONSE turn_id=%s event=json_decoded processing_ms=%.2f", turn_id, (time.perf_counter() - parse_started) * 1000)
                self._log_attempt(turn_id, attempt, total_attempts, started, "success", None, status_code, 0, audio_bytes, content_type, trace_times)
                return result
            except (httpx.TimeoutException, httpx.NetworkError) as error:
                metrics.increment("gemini.generate.failures")
                logger.warning("Gemini network failure turn_id=%s model=%s attempt=%d/%d error_type=%s", turn_id, model, attempt + 1, total_attempts, type(error).__name__)
                if attempt >= self.settings.gemini_max_retries:
                    self._log_attempt(turn_id, attempt, total_attempts, started, "failure", type(error).__name__, status_code, 0, audio_bytes, content_type, trace_times)
                    raise GeminiProviderError("Gemini request timed out or the network is unavailable.") from error
                backoff = min(2 ** attempt, 8)
                self._log_attempt(turn_id, attempt, total_attempts, started, "retry", type(error).__name__, status_code, backoff, audio_bytes, content_type, trace_times)
                metrics.increment("gemini.generate.retries")
                await asyncio.sleep(backoff)
            except asyncio.CancelledError:
                self._log_attempt(turn_id, attempt, total_attempts, started, "cancelled", "CancelledError", status_code, 0, audio_bytes, content_type, trace_times)
                raise
            except GeminiProviderError as error:
                self._log_attempt(turn_id, attempt, total_attempts, started, "failure", type(error).__name__, error.status_code, 0, audio_bytes, content_type, trace_times)
                raise
            except Exception as error:
                self._log_attempt(turn_id, attempt, total_attempts, started, "failure", type(error).__name__, status_code, 0, audio_bytes, content_type, trace_times)
                raise
        raise GeminiProviderError("Gemini is temporarily rate limited.", 429)

    def _log_attempt(
        self,
        turn_id: str,
        attempt: int,
        total_attempts: int,
        started: float,
        outcome: str,
        exception_category: str | None,
        status_code: int | None,
        backoff: float,
        audio_bytes: int,
        content_type: str,
        trace_times: dict[str, float],
    ) -> None:
        def duration(start_key: str, end_key: str) -> float | str:
            if start_key not in trace_times or end_key not in trace_times:
                return "unavailable"
            return round((trace_times[end_key] - trace_times[start_key]) * 1000, 2)

        logger.info(
            "IELTS_STT_ATTEMPT turn_id=%s attempt=%d total_attempts=%d duration_ms=%.2f outcome=%s exception_category=%s http_status=%s timeout_seconds=%s backoff_seconds=%.2f audio_bytes=%d content_type=%s request_body_upload_ms=%s response_headers_wait_ms=%s response_body_download_ms=%s",
            turn_id, attempt + 1, total_attempts, (time.perf_counter() - started) * 1000,
            outcome, exception_category or "none", status_code if status_code is not None else "none",
            self.settings.gemini_timeout_seconds, backoff, audio_bytes, content_type,
            duration("upload_started", "upload_complete"),
            duration("headers_started", "headers_complete"),
            duration("body_started", "body_complete"),
        )
