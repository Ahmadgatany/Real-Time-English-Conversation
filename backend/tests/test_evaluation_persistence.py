import asyncio
import json
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select

from app.api.evaluation import evaluate_exam
from app.core.config import Settings
from app.db.database import create_database
from app.db.migrations import run_database_migrations
from app.db.models import Conversation, EvaluationRecord, PracticeAttempt, User


def test_evaluation_and_practice_attempt_persist(tmp_path) -> None:
    async def scenario() -> None:
        settings = Settings(database_url=f"sqlite+aiosqlite:///{tmp_path / 'evaluation.db'}")
        engine, factory = create_database(settings)
        await run_database_migrations(engine)
        async with factory() as session:
            user = User(email="evaluation@example.com", password_hash="hash", display_name="Evaluation")
            session.add(user)
            await session.flush()
            conversation = Conversation(user_id=user.id, topic="IELTS Speaking", mode="ielts")
            session.add(conversation)
            await session.flush()
            practice_conversation = Conversation(user_id=user.id, topic="Coach practice", mode="practice")
            session.add(practice_conversation)
            await session.flush()
            evaluation = EvaluationRecord(
                conversation_id=conversation.id,
                scores={"overall": 6.0},
                metrics={"speech": {"word_count": 20}},
                feedback={"strengths": ["clear ideas"]},
                recommendations=["Add examples"],
                coach_exercises=[{"skill": "fluency", "prompt": "Speak", "target_duration_seconds": 60}],
            )
            session.add(evaluation)
            await session.flush()
            practice = PracticeAttempt(
                evaluation_id=evaluation.id,
                conversation_id=practice_conversation.id,
                user_id=user.id,
                skill="fluency",
                prompt="Speak for one minute",
            )
            session.add(practice)
            await session.commit()
            assert evaluation.id and practice.id
        await engine.dispose()

    asyncio.run(scenario())


class FakeIELTSLanguageModel:
    def __init__(self, should_fail=False):
        self.should_fail = should_fail
        self.prompts = []

    async def respond(self, messages):
        self.prompts.extend(message["content"] for message in messages)
        if self.should_fail:
            raise RuntimeError("temporary provider failure")
        names = ["fluency_coherence", "lexical_resource", "grammatical_range_accuracy"]
        criteria = {
            name: {
                "band_estimate": 6.0,
                "explanation": "Grounded feedback from the candidate transcript.",
                "strengths": ["A clear reason is given."],
                "improvements": ["Add one detail."],
                "examples": ["I enjoy learning"],
            }
            for name in names
        }
        return json.dumps({"criteria": criteria, "linguistic_analysis": {}})


def test_ielts_evaluation_persists_once_uses_only_saved_answers_and_can_retry_provider_failure(tmp_path):
    async def scenario():
        settings = Settings(database_url=f"sqlite+aiosqlite:///{tmp_path / 'ielts-evaluation.db'}")
        engine, factory = create_database(settings)
        await run_database_migrations(engine)
        provider = FakeIELTSLanguageModel(should_fail=True)
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(ai_provider=provider)))
        async with factory() as session:
            user = User(email="ielts-evaluation@example.com", password_hash="hash", display_name="Candidate")
            session.add(user)
            await session.flush()
            conversation = Conversation(
                user_id=user.id,
                topic="Part 1 practice",
                mode="ielts",
                exam_config={"mode": "practice", "parts": [1], "topics": {"1": "home"}},
                exam_state={
                    "state": "FINISHED",
                    "answers": [
                        {"state": "INTRO", "text": "Candidate hometown secret"},
                        {"state": "PART_1", "text": "I enjoy learning because it helps me understand new ideas and gives me useful skills for work."},
                        {"state": "PART_1", "text": "I also enjoy reading with my family because we can share interesting stories and discuss different viewpoints."},
                        {"state": "PART_3", "text": "This unrelated earlier question is excluded."},
                    ],
                },
                feedback={"completed": True},
                ended_at=datetime.now(UTC),
                duration_seconds=120,
            )
            session.add(conversation)
            await session.commit()
            await session.refresh(conversation)

            with pytest.raises(HTTPException) as failure:
                await evaluate_exam(conversation, session, request)
            assert failure.value.status_code == 503
            assert await session.scalar(select(func.count()).select_from(EvaluationRecord)) == 0
            assert "hometown secret" not in provider.prompts[-1]
            assert "unrelated earlier question" not in provider.prompts[-1]

            provider.should_fail = False
            first = await evaluate_exam(conversation, session, request)
            second = await evaluate_exam(conversation, session, request)
            assert first.id == second.id
            assert first.scores["pronunciation"] is None
            assert "overall" not in first.scores
            assert await session.scalar(select(func.count()).select_from(EvaluationRecord)) == 1
        await engine.dispose()

    asyncio.run(scenario())
