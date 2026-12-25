"""IELTS-only streaming adapter for Gemini Interactions TTS."""

import asyncio
import base64
import json
import logging
from collections.abc import AsyncIterator

import httpx

from app.core.config import Settings

logger = logging.getLogger(__name__)


class IELTSStreamingTTSError(RuntimeError):
    pass


class IELTSStreamingTTS:
    URL = "https://generativelanguage.googleapis.com/v1beta/interactions"

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    async def stream(self, text: str) -> AsyncIterator[bytes]:
        if not self.settings.gemini_api_key:
            raise IELTSStreamingTTSError("Gemini API key is not configured")
        payload = {
            "model": self.settings.gemini_tts_model,
            "input": [{"type": "user_input", "content": [{"type": "text", "text": text}]}],
            "response_format": {"type": "audio", "mime_type": "audio/l16", "sample_rate": 24000},
            "generation_config": {"speech_config": [{"voice": self.settings.gemini_tts_voice}]},
            "stream": True,
        }
        if self.settings.gemini_tts_style.strip():
            payload["input"][0]["content"][0]["annotations"] = [{
                "type": "speech_metadata",
                "style": self.settings.gemini_tts_style.strip(),
            }]
        chunks = 0
        completed = False
        data_lines: list[str] = []
        try:
            timeout = httpx.Timeout(self.settings.gemini_timeout_seconds)
            async with httpx.AsyncClient(timeout=timeout) as client:
                async with client.stream(
                    "POST", self.URL,
                    headers={"x-goog-api-key": self.settings.gemini_api_key, "accept": "text/event-stream"},
                    json=payload,
                ) as response:
                    if not response.is_success:
                        logger.warning("IELTS streaming TTS HTTP error status=%d", response.status_code)
                        raise IELTSStreamingTTSError(f"Gemini TTS returned HTTP {response.status_code}")
                    async for line in response.aiter_lines():
                        if line.startswith("data:"):
                            data_lines.append(line[5:].strip())
                            continue
                        if line or not data_lines:
                            continue
                        raw = "\n".join(data_lines)
                        data_lines.clear()
                        if raw == "[DONE]":
                            continue
                        try:
                            event = json.loads(raw)
                        except (TypeError, ValueError) as exc:
                            raise IELTSStreamingTTSError("Gemini TTS returned malformed SSE JSON") from exc
                        event_type = event.get("event_type")
                        if event_type == "error":
                            raise IELTSStreamingTTSError("Gemini TTS stream returned an error event")
                        if event_type == "interaction.completed":
                            completed = event.get("interaction", {}).get("status") == "completed"
                        delta = event.get("delta") or {}
                        if event_type == "step.delta" and delta.get("type") == "audio":
                            try:
                                chunk = base64.b64decode(delta.get("data", ""), validate=True)
                            except (ValueError, TypeError) as exc:
                                raise IELTSStreamingTTSError("Gemini TTS returned malformed audio data") from exc
                            if not chunk or len(chunk) % 2:
                                raise IELTSStreamingTTSError("Gemini TTS returned an empty or malformed PCM chunk")
                            chunks += 1
                            yield chunk
            if not completed or not chunks:
                raise IELTSStreamingTTSError("Gemini TTS completed without usable audio")
        except asyncio.CancelledError:
            raise
        except IELTSStreamingTTSError:
            raise
        except httpx.TimeoutException as exc:
            raise IELTSStreamingTTSError("Gemini TTS request timed out") from exc
        except httpx.HTTPError as exc:
            raise IELTSStreamingTTSError("Gemini TTS network request failed") from exc
