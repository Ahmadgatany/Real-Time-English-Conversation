import asyncio
from datetime import UTC, datetime
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import select

from app import main
from app.db.models import Conversation, EvaluationRecord


class BrokenLanguageModel:
    async def respond(self, messages):
        raise RuntimeError("temporary evaluation outage")


def _signup(client: TestClient, label: str) -> None:
    response = client.post("/api/auth/signup", json={
        "email": f"{label}-{uuid4()}@example.com",
        "password": "password123",
        "display_name": label,
    })
    assert response.status_code == 201


def _completed_exam(client: TestClient, *, mode: str = "full_mock", parts=None, with_evaluation=True, pronunciation_available=False):
    parts = parts or ([1, 2, 3] if mode == "full_mock" else [2])
    config = {"mode": mode, "parts": parts, "topics": {}}
    created = client.post("/api/conversations", json={
        "topic": "IELTS report fixture", "mode": "ielts", "exam_config": config,
    })
    assert created.status_code == 201
    conversation_id = created.json()["id"]
    saved_answers = [
        {"state": "INTRO", "question_index": 0, "text": "My name is Candidate."},
        {"state": "PART_1", "question_index": 0, "text": "I enjoy reading after work."},
        {"state": "LONG_TURN", "question_index": None, "text": "I learned a useful skill with help from a friend."},
        {"state": "PART_3", "question_index": 0, "text": "People can learn through shared projects."},
    ]

    async def save_fixture():
        async with main.session_factory() as session:
            conversation = await session.scalar(select(Conversation).where(Conversation.id == conversation_id))
            conversation.started_at = datetime(2026, 1, 2, tzinfo=UTC)
            conversation.ended_at = datetime(2026, 1, 2, 0, 5, tzinfo=UTC)
            conversation.duration_seconds = 300
            conversation.feedback = {"completed": True}
            conversation.exam_state = {
                "state": "FINISHED",
                "selected_part1": ["What do you enjoy reading?"],
                "selected_part3": ["How can people learn from one another?"],
                "cue_card": {"prompt": "Describe a skill you learned.", "points": ["who helped you", "why it was useful"]},
                "answers": saved_answers,
            }
            if with_evaluation:
                scores = {"fluency": 6.0, "vocabulary": 6.5, "grammar": 5.5, "pronunciation": 6.0 if pronunciation_available else None}
                if pronunciation_available:
                    scores["overall"] = 6.0
                session.add(EvaluationRecord(
                    conversation_id=conversation_id,
                    scores=scores,
                    metrics={},
                    feedback={"estimate_notice": "AI estimate only", "criteria": {
                        "fluency_coherence": {"band_estimate": 6.0, "explanation": "Ideas are connected.", "strengths": ["Clear reason"], "improvements": ["Add a detail"], "examples": ["I enjoy reading"]},
                        "lexical_resource": {"band_estimate": 6.5, "explanation": "Vocabulary is appropriate.", "strengths": ["Useful vocabulary"], "improvements": ["Use more precise verbs"], "examples": []},
                        "grammatical_range_accuracy": {"band_estimate": 5.5, "explanation": "Simple structures are mostly clear.", "strengths": ["Clear sentence"], "improvements": ["Try a subordinate clause"], "examples": []},
                        "pronunciation": {"band_estimate": 6.0 if pronunciation_available else None, "explanation": "Audio-based feedback is available." if pronunciation_available else "No audio-derived pronunciation evidence is available.", "strengths": ["Key words were clear."] if pronunciation_available else [], "improvements": ["Make word endings clearer."] if pronunciation_available else ["Audio evidence is needed"], "examples": [], "evidence_available": pronunciation_available},
                    }},
                    recommendations=["Add a specific example"],
                    coach_exercises=[],
                ))
            await session.commit()

    asyncio.run(save_fixture())
    return conversation_id


def test_ielts_history_is_owned_and_reports_completed_incomplete_and_active_sessions():
    with TestClient(main.app) as client:
        _signup(client, "First")
        completed_id = _completed_exam(client, pronunciation_available=True)
        incomplete = client.post("/api/conversations", json={"mode": "ielts", "exam_config": {"mode": "practice", "parts": [1], "topics": {}}})
        assert incomplete.status_code == 201
        incomplete_id = incomplete.json()["id"]
        assert client.post(f"/api/conversations/{incomplete_id}/end", json={"duration_seconds": 14}).status_code == 200
        active = client.post("/api/conversations", json={"mode": "ielts", "exam_config": {"mode": "practice", "parts": [3], "topics": {}}})
        assert active.status_code == 201

        history = client.get("/api/ielts/history")
        assert history.status_code == 200
        entries = {item["conversation_id"]: item for item in history.json()}
        assert entries[completed_id]["status"] == "completed"
        assert entries[completed_id]["evaluation_status"] == "available"
        assert entries[completed_id]["overall_band"] == 6.0
        assert entries[incomplete_id]["status"] == "incomplete"
        assert entries[incomplete_id]["evaluation_status"] == "not_ready"
        assert entries[active.json()["id"]]["status"] == "active"

        client.post("/api/auth/logout")
        _signup(client, "Second")
        assert client.get("/api/ielts/history").json() == []
        assert client.get(f"/api/ielts/{completed_id}/report").status_code == 404


def test_report_loads_saved_criterion_feedback_answers_and_does_not_edit_exam_state():
    with TestClient(main.app) as client:
        _signup(client, "Report")
        conversation_id = _completed_exam(client)

        async def before():
            async with main.session_factory() as session:
                conversation = await session.scalar(select(Conversation).where(Conversation.id == conversation_id))
                return conversation.exam_state.copy()

        original_state = asyncio.run(before())
        report = client.get(f"/api/ielts/{conversation_id}/report")
        assert report.status_code == 200
        body = report.json()
        assert body["status"] == "completed"
        assert body["evaluation"]["scores"]["pronunciation"] is None
        assert "overall" not in body["evaluation"]["scores"]
        assert body["evaluation"]["feedback"]["criteria"]["pronunciation"]["explanation"].startswith("No audio")
        answers = body["answers"]
        assert any(item["question"] == "What do you enjoy reading?" and item["answer"] == "I enjoy reading after work." for item in answers)
        assert any(item["question"].startswith("Describe a skill you learned.") and "who helped you" in item["question"] for item in answers)
        assert any(item["answer"] == "My name is Candidate." for item in answers)
        assert all("unrelated" not in item["answer"] for item in answers)
        reloaded = client.get(f"/api/ielts/{conversation_id}/report")
        assert reloaded.status_code == 200
        assert reloaded.json()["answers"] == answers

        async def after():
            async with main.session_factory() as session:
                conversation = await session.scalar(select(Conversation).where(Conversation.id == conversation_id))
                return conversation.exam_state.copy()

        assert asyncio.run(after()) == original_state


def test_full_mock_report_displays_overall_when_all_four_criteria_exist():
    with TestClient(main.app) as client:
        _signup(client, "FullScore")
        conversation_id = _completed_exam(client, pronunciation_available=True)
        report = client.get(f"/api/ielts/{conversation_id}/report")
        assert report.status_code == 200
        assert report.json()["evaluation"]["scores"]["overall"] == 6.0
        assert report.json()["evaluation"]["scores"]["pronunciation"] == 6.0


def test_practice_and_missing_evaluation_report_never_claims_overall_band():
    with TestClient(main.app) as client:
        _signup(client, "Practice")
        conversation_id = _completed_exam(client, mode="practice", parts=[2], with_evaluation=False)
        report = client.get(f"/api/ielts/{conversation_id}/report")
        assert report.status_code == 200
        body = report.json()
        assert body["evaluation"] is not None
        assert body["evaluation"]["scores"].get("overall") is None
        assert all(item["part"] == 2 for item in body["answers"])


def test_incomplete_report_has_no_evaluation_and_active_report_is_unavailable():
    with TestClient(main.app) as client:
        _signup(client, "Incomplete")
        created = client.post("/api/conversations", json={"mode": "ielts"})
        active_id = created.json()["id"]
        assert client.get(f"/api/ielts/{active_id}/report").status_code == 409
        ended = client.post(f"/api/conversations/{active_id}/end", json={"duration_seconds": 8})
        assert ended.status_code == 200
        report = client.get(f"/api/ielts/{active_id}/report")
        assert report.status_code == 200
        assert report.json()["status"] == "incomplete"
        assert report.json()["evaluation"] is None


def test_completed_report_still_returns_saved_answers_when_evaluation_provider_is_down():
    with TestClient(main.app) as client:
        _signup(client, "ProviderDown")
        conversation_id = _completed_exam(client, with_evaluation=False)
        original_provider = main.app.state.ai_provider
        main.app.state.ai_provider = BrokenLanguageModel()
        try:
            async def add_evidence():
                async with main.session_factory() as session:
                    conversation = await session.scalar(select(Conversation).where(Conversation.id == conversation_id))
                    exam_state = dict(conversation.exam_state)
                    exam_state["answers"] = [
                        {"state": "PART_1", "question_index": 0, "text": "I enjoy reading because stories help me relax, learn unfamiliar words, and understand how other people see the world."},
                        {"state": "PART_3", "question_index": 0, "text": "Shared experiences help people learn since they can compare ideas and explain what worked for them."},
                    ]
                    conversation.exam_state = exam_state
                    await session.commit()

            asyncio.run(add_evidence())
            response = client.get(f"/api/ielts/{conversation_id}/report")
            assert response.status_code == 200
            assert response.json()["evaluation_status"] == "pending"
            assert response.json()["evaluation"] is None
            assert len(response.json()["answers"]) == 2
        finally:
            main.app.state.ai_provider = original_provider
