"""Isolated deterministic API server used only by Playwright browser tests."""

from __future__ import annotations

import asyncio
import json
import os
import wave
from io import BytesIO
from pathlib import Path
from time import time

import uvicorn
from fastapi import Header, HTTPException
from sqlalchemy import func, select


def _validate_test_environment() -> None:
	if os.getenv("ENVIRONMENT") != "test" or os.getenv("E2E_TEST_MODE") != "1":
		raise SystemExit("The E2E server requires ENVIRONMENT=test and E2E_TEST_MODE=1")
	url = os.getenv("DATABASE_URL", "")
	if not url.startswith("sqlite+aiosqlite:///") or "ielts-browser-e2e-" not in url:
		raise SystemExit("The E2E server requires its isolated temporary SQLite database")
	if not os.getenv("E2E_CONTROL_TOKEN"):
		raise SystemExit("E2E_CONTROL_TOKEN is required")
	temp_dir = Path(os.environ["E2E_TEMP_DIR"]).resolve()
	if "ielts-browser-e2e-" not in temp_dir.name:
		raise SystemExit("E2E_TEMP_DIR must be a generated browser test directory")
	(temp_dir / "backend.pid").write_text(str(os.getpid()), encoding="ascii")


class DeterministicProvider:
	def __init__(self, settings) -> None:
		self.settings = settings

	async def transcribe(self, audio: bytes, content_type: str) -> str:
		return audio.decode("utf-8", errors="ignore").strip()

	async def respond(self, messages: list[dict[str, str]]) -> str:
		text = " ".join(message.get("content", "") for message in messages)
		if "criteria" in text and "fluency_coherence" in text:
			example = "I enjoy learning English" if "I enjoy learning English" in text else ""
			return json.dumps({
				"criteria": {
					"fluency_coherence": {"band_estimate": 6, "explanation": "Ideas are connected in the recorded answers.", "strengths": ["Answers include reasons."], "improvements": ["Extend one answer with an example."], "examples": [example] if example else []},
					"lexical_resource": {"band_estimate": 5.5, "explanation": "The transcript uses relevant vocabulary.", "strengths": ["Relevant topic words are used."], "improvements": ["Add more precise descriptors."], "examples": []},
					"grammatical_range_accuracy": {"band_estimate": 6, "explanation": "The transcript contains clear complete sentences.", "strengths": ["Complete sentences communicate meaning."], "improvements": ["Vary sentence openings."], "examples": []},
				},
				"linguistic_analysis": {},
			})
		return "This is a deterministic response for the isolated browser test."

	async def respond_stream(self, messages: list[dict[str, str]]):
		yield "This is a deterministic response for the isolated browser test."

	async def synthesize(self, text: str):
		if os.getenv("E2E_FAIL_FIRST_TTS") == "1" and not getattr(self, "_failed_tts", False):
			self._failed_tts = True
			await asyncio.sleep(0.4)
			raise RuntimeError("Deterministic E2E TTS failure")
		output = BytesIO()
		with wave.open(output, "wb") as wav:
			wav.setnchannels(1)
			wav.setsampwidth(2)
			wav.setframerate(24000)
			wav.writeframes(b"\0\0" * 2400)
		yield output.getvalue()


_validate_test_environment()
from app import main
from app.db.models import Conversation, EvaluationRecord

main.ai_provider = DeterministicProvider(main.settings)
app = main.app
session_factory = main.session_factory


@app.post("/__e2e/expire-preparation/{conversation_id}")
async def expire_preparation(conversation_id: str, x_e2e_control: str | None = Header(default=None)):
	return await _expire_exam_deadline(conversation_id, x_e2e_control, {"PREPARATION"})


@app.post("/__e2e/expire-deadline/{conversation_id}")
async def expire_exam_deadline(conversation_id: str, x_e2e_control: str | None = Header(default=None)):
	return await _expire_exam_deadline(conversation_id, x_e2e_control, {"PREPARATION", "LONG_TURN"})


async def _expire_exam_deadline(conversation_id: str, control_token: str | None, allowed_states: set[str]):
	if control_token != os.environ["E2E_CONTROL_TOKEN"]:
		raise HTTPException(status_code=404)
	async with session_factory() as session:
		conversation = await session.scalar(select(Conversation).where(Conversation.id == conversation_id))
		if not conversation or conversation.mode != "ielts" or not conversation.exam_state:
			raise HTTPException(status_code=404)
		state = dict(conversation.exam_state)
		if state.get("state") not in allowed_states:
			raise HTTPException(status_code=409, detail="Exam is not in an expirable timed phase")
		state["deadline_at"] = time() - 1
		conversation.exam_state = state
		await session.commit()
	return {"ok": True}


@app.get("/__e2e/progress/{conversation_id}")
async def get_exam_progress(conversation_id: str, x_e2e_control: str | None = Header(default=None)):
	if x_e2e_control != os.environ["E2E_CONTROL_TOKEN"]:
		raise HTTPException(status_code=404)
	async with session_factory() as session:
		conversation = await session.scalar(select(Conversation).where(Conversation.id == conversation_id))
		if not conversation or conversation.mode != "ielts":
			raise HTTPException(status_code=404)
		answer_count = len((conversation.exam_state or {}).get("answers", []))
		evaluation_count = await session.scalar(
			select(func.count()).select_from(EvaluationRecord).where(EvaluationRecord.conversation_id == conversation_id)
		)
		return {
			"state": (conversation.exam_state or {}).get("state"),
			"deadline_at": (conversation.exam_state or {}).get("deadline_at"),
			"answer_count": answer_count,
			"evaluation_count": evaluation_count,
			"completed": (conversation.feedback or {}).get("completed"),
		}


if __name__ == "__main__":
	uvicorn.run(app, host="127.0.0.1", port=8100, log_level="warning")
