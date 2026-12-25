"""A small, provider-isolated Gemini Live WebSocket client.

The browser never receives the Gemini key.  Keeping this bridge behind FastAPI
also makes it portable to any container/WebSocket-capable cloud platform.
"""
from __future__ import annotations

import base64
import json
from collections.abc import AsyncIterator
from typing import Any

from app.core.config import Settings
from app.services.ai.providers import GeminiProviderError


class GeminiLiveSession:
    def __init__(self, settings: Settings, *, system_instruction: str, transcription_only: bool = False) -> None:
        self.settings = settings
        self.system_instruction = system_instruction
        self.transcription_only = transcription_only
        self._socket: Any | None = None

    async def connect(self) -> None:
        if not self.settings.gemini_api_key:
            raise GeminiProviderError("GEMINI_API_KEY is not configured")
        try:
            from websockets.asyncio.client import connect
        except ImportError as error:  # pragma: no cover - deployment dependency guard
            raise GeminiProviderError("The websockets package is required for Gemini Live.") from error
        endpoint = (
            "wss://generativelanguage.googleapis.com/ws/"
            "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
            f"?key={self.settings.gemini_api_key}"
        )
        self._socket = await connect(endpoint, open_timeout=self.settings.gemini_timeout_seconds)
        setup: dict[str, Any] = {
            "model": f"models/{self.settings.gemini_live_transcribe_model if self.transcription_only else self.settings.gemini_live_model}",
            "generationConfig": {"responseModalities": ["TEXT"] if self.transcription_only else ["AUDIO"]},
            "inputAudioTranscription": {"languageCodes": ["en-US"]} if self.transcription_only else {},
            "realtimeInputConfig": {"automaticActivityDetection": {"disabled": True}},
        }
        if not self.transcription_only:
            setup["generationConfig"]["speechConfig"] = {"voiceConfig": {"prebuiltVoiceConfig": {
                "voiceName": self.settings.gemini_live_voice,
            }}}
            setup["systemInstruction"] = {"parts": [{"text": self.system_instruction}]}
            setup["outputAudioTranscription"] = {}
        await self._socket.send(json.dumps({"setup": setup}))
        # A setupComplete message is required before realtime input.
        setup = json.loads(await self._socket.recv())
        if "setupComplete" not in setup:
            await self.close()
            raise GeminiProviderError("Gemini Live did not accept the session setup.")

    async def start_activity(self) -> None:
        await self._send({"realtimeInput": {"activityStart": {}}})

    async def send_audio(self, pcm: bytes) -> None:
        await self._send({"realtimeInput": {"audio": {
            "data": base64.b64encode(pcm).decode("ascii"),
            "mimeType": "audio/pcm;rate=16000",
        }}})

    async def end_activity(self) -> None:
        await self._send({"realtimeInput": {"activityEnd": {}}})

    async def restore_context(self, messages: list[dict[str, str]]) -> None:
        """Seed a newly opened Live session with the saved text history."""
        turns = [
            {
                "role": "model" if message.get("role") == "assistant" else "user",
                "parts": [{"text": message.get("content", "")}],
            }
            for message in messages[-12:]
            if message.get("content", "").strip()
        ]
        if turns:
            await self._send({"clientContent": {"turns": turns, "turnComplete": False}})

    async def _send(self, payload: dict[str, Any]) -> None:
        if self._socket is None:
            raise GeminiProviderError("Gemini Live session is not connected.")
        await self._socket.send(json.dumps(payload))

    async def receive(self) -> AsyncIterator[dict[str, Any]]:
        if self._socket is None:
            return
        async for raw in self._socket:
            yield json.loads(raw)

    async def close(self) -> None:
        if self._socket is not None:
            await self._socket.close()
            self._socket = None
