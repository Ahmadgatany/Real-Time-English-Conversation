import asyncio

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.deps import current_user, db_session
from app.api.schemas import (
    EvaluationOutput,
    IELTSHistoryItem,
    IELTSReportEvaluation,
    IELTSReportOutput,
    PracticeCreate,
    PracticeOutput,
)
from app.db.models import Conversation, EvaluationRecord, PracticeAttempt, User
from app.services.evaluation.engine import EvaluationEngine, EvaluationProviderError

router = APIRouter(prefix="/api", tags=["evaluation"])
_evaluation_locks: dict[str, asyncio.Lock] = {}
_INTRO_QUESTIONS = (
    "Can you tell me your full name, please?",
    "What is the name of the place you come from?",
)
_REPORT_SCORE_KEYS = {"fluency", "vocabulary", "grammar", "pronunciation", "overall"}


def _safe_ielts_band(value) -> float | None:
    try:
        return EvaluationEngine._validated_band(value)
    except (TypeError, ValueError):
        return None


async def owned_evaluation(evaluation_id: str, user: User, session: AsyncSession) -> EvaluationRecord:
    evaluation = await session.scalar(
        select(EvaluationRecord)
        .join(EvaluationRecord.conversation)
        .where(EvaluationRecord.id == evaluation_id, Conversation.user_id == user.id)
        .options(selectinload(EvaluationRecord.practice_attempts))
    )
    if not evaluation:
        raise HTTPException(status_code=404, detail="Evaluation not found")
    return evaluation


async def evaluate_exam(
    conversation: Conversation,
    session: AsyncSession,
    request: Request,
) -> EvaluationRecord:
    lock = _evaluation_locks.setdefault(conversation.id, asyncio.Lock())
    async with lock:
        # The conversation row lock coordinates retries handled by different API workers.
        locked_conversation = await session.scalar(
            select(Conversation)
            .where(Conversation.id == conversation.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if locked_conversation is None:
            raise HTTPException(status_code=404, detail="Conversation not found")
        conversation = locked_conversation
        existing = await session.scalar(
            select(EvaluationRecord).where(EvaluationRecord.conversation_id == conversation.id)
        )
        if existing:
            return existing
        exam_state = conversation.exam_state or {}
        exam_config = conversation.exam_config or {}
        completed = (
            conversation.ended_at is not None
            and exam_state.get("state") == "FINISHED"
            and (conversation.feedback or {}).get("completed") is not False
        )
        if not completed:
            raise HTTPException(status_code=409, detail="Only a completed IELTS session can be evaluated")
        exam_mode = exam_config.get("mode")
        parts = exam_config.get("parts", [])
        if exam_mode not in {"full_mock", "practice"} or not isinstance(parts, list):
            raise HTTPException(status_code=409, detail="The saved IELTS configuration is unavailable")
        engine = EvaluationEngine(request.app.state.ai_provider)
        try:
            result = await engine.evaluate_ielts(
                exam_state.get("answers", []),
                exam_mode=exam_mode,
                selected_parts=parts,
                completed=completed,
                duration_seconds=conversation.duration_seconds,
                audio_metrics=(conversation.feedback or {}).get("audio_metrics"),
            )
        except EvaluationProviderError as error:
            raise HTTPException(
                status_code=503,
                detail="IELTS evaluation is temporarily unavailable. You can retry without restarting the exam.",
            ) from error
        result_data = result.as_dict()
        scores = result_data["scores"]
        if any(
            score is not None and EvaluationEngine._validated_band(score) != score
            for score in scores.values()
        ):
            raise ValueError("IELTS evaluation contains an invalid criterion band")
        if exam_mode == "practice" and "overall" in scores:
            raise ValueError("Practice evaluation cannot contain an overall IELTS band")
        evaluation = EvaluationRecord(
            conversation_id=conversation.id,
            scores=scores,
            metrics=result.metrics,
            feedback=result.feedback,
            recommendations=result.recommendations,
            coach_exercises=result.coach_exercises,
        )
        session.add(evaluation)
        await session.commit()
        await session.refresh(evaluation)
        return evaluation


@router.get("/conversations/{conversation_id}/evaluation", response_model=EvaluationOutput)
async def get_evaluation(
    conversation_id: str,
    request: Request,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(db_session),
) -> EvaluationRecord:
    conversation = await session.scalar(
        select(Conversation)
        .where(Conversation.id == conversation_id, Conversation.user_id == user.id)
        .options(selectinload(Conversation.messages))
    )
    if not conversation:
        raise HTTPException(status_code=404, detail="Conversation not found")
    if (
        conversation.mode != "ielts"
        or conversation.ended_at is None
        or (conversation.exam_state or {}).get("state") != "FINISHED"
        or (conversation.feedback or {}).get("completed") is False
    ):
        raise HTTPException(status_code=409, detail="Evaluation is available after a completed IELTS exam")
    return await evaluate_exam(conversation, session, request)


@router.get("/ielts/history", response_model=list[IELTSHistoryItem])
async def ielts_history(
    user: User = Depends(current_user),
    session: AsyncSession = Depends(db_session),
) -> list[dict]:
    rows = await session.execute(
        select(Conversation, EvaluationRecord)
        .outerjoin(EvaluationRecord, EvaluationRecord.conversation_id == Conversation.id)
        .where(Conversation.user_id == user.id, Conversation.mode == "ielts")
        .order_by(Conversation.started_at.desc())
    )
    history = []
    for conversation, evaluation in rows:
        config = conversation.exam_config or {}
        exam_mode = config.get("mode") or "full_mock"
        if exam_mode not in {"full_mock", "practice"}:
            exam_mode = "full_mock"
        parts = config.get("parts") or ([1, 2, 3] if exam_mode == "full_mock" else [1])
        if not isinstance(parts, list) or not parts or any(part not in {1, 2, 3} for part in parts):
            parts = [1, 2, 3] if exam_mode == "full_mock" else [1]
        state = conversation.exam_state or {}
        completed = (
            conversation.ended_at is not None
            and state.get("state") == "FINISHED"
            and (conversation.feedback or {}).get("completed") is not False
        )
        status_value = "completed" if completed else "incomplete" if conversation.ended_at else "active"
        history.append({
            "conversation_id": conversation.id,
            "started_at": conversation.started_at,
            "ended_at": conversation.ended_at,
            "mode": exam_mode,
            "parts": parts,
            "status": status_value,
            "evaluation_status": "available" if evaluation else "pending" if completed else "not_ready",
            "overall_band": (
                _safe_ielts_band((evaluation.scores or {}).get("overall"))
                if evaluation and exam_mode == "full_mock"
                else None
            ),
        })
    return history


@router.get("/ielts/{conversation_id}/report", response_model=IELTSReportOutput)
async def get_ielts_report(
    conversation_id: str,
    request: Request,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(db_session),
) -> dict:
    conversation = await session.scalar(
        select(Conversation)
        .where(
            Conversation.id == conversation_id,
            Conversation.user_id == user.id,
            Conversation.mode == "ielts",
        )
    )
    if not conversation:
        raise HTTPException(status_code=404, detail="IELTS exam not found")
    if conversation.ended_at is None:
        raise HTTPException(status_code=409, detail="An active IELTS session does not have a report yet")
    config = conversation.exam_config or {}
    exam_mode = config.get("mode") or "full_mock"
    if exam_mode not in {"full_mock", "practice"}:
        exam_mode = "full_mock"
    parts = config.get("parts") or ([1, 2, 3] if exam_mode == "full_mock" else [1])
    if not isinstance(parts, list) or not parts or any(part not in {1, 2, 3} for part in parts):
        parts = [1, 2, 3] if exam_mode == "full_mock" else [1]
    state = conversation.exam_state or {}
    completed = (
        conversation.ended_at is not None
        and state.get("state") == "FINISHED"
        and (conversation.feedback or {}).get("completed") is not False
    )
    evaluation_output = None
    if completed:
        try:
            evaluation = await evaluate_exam(conversation, session, request)
        except HTTPException as error:
            if error.status_code != 503:
                raise
        else:
            saved_scores = evaluation.scores or {}
            report_scores = {
                key: _safe_ielts_band(value)
                for key, value in saved_scores.items()
                if key in _REPORT_SCORE_KEYS and (key != "overall" or exam_mode == "full_mock")
            }
            saved_feedback = evaluation.feedback or {}
            report_feedback = {
                key: saved_feedback[key]
                for key in ("criteria", "estimate_notice", "overall_band_available")
                if key in saved_feedback
            }
            evaluation_output = IELTSReportEvaluation(
                scores=report_scores,
                feedback=report_feedback,
                recommendations=evaluation.recommendations or [],
                is_ai_estimate=evaluation.is_ai_estimate,
            )

    selected_part1 = state.get("selected_part1", [])
    selected_part3 = state.get("selected_part3", [])
    cue_card = state.get("cue_card") or {}
    answers = []
    saved_answers = state.get("answers", [])
    for answer in saved_answers if isinstance(saved_answers, list) else []:
        if not isinstance(answer, dict) or not isinstance(answer.get("text"), str):
            continue
        answer_state = answer.get("state")
        index = answer.get("question_index")
        question = ""
        part = None
        if answer_state == "INTRO":
            part = 1
            question = _INTRO_QUESTIONS[index] if isinstance(index, int) and 0 <= index < len(_INTRO_QUESTIONS) else "Introduction question"
        elif answer_state == "PART_1":
            part = 1
            question = selected_part1[index] if isinstance(index, int) and 0 <= index < len(selected_part1) else "Part 1 question"
        elif answer_state == "LONG_TURN":
            part = 2
            question = " ".join(filter(None, [cue_card.get("prompt"), *cue_card.get("points", [])]))
        elif answer_state == "PART_3":
            part = 3
            question = selected_part3[index] if isinstance(index, int) and 0 <= index < len(selected_part3) else "Part 3 discussion question"
        if part in parts:
            answers.append({"part": part, "question": question, "answer": answer["text"]})

    return {
        "conversation_id": conversation.id,
        "started_at": conversation.started_at,
        "ended_at": conversation.ended_at,
        "duration_seconds": conversation.duration_seconds,
        "mode": exam_mode,
        "parts": parts,
        "status": "completed" if completed else "incomplete",
        "evaluation_status": "available" if evaluation_output else "pending" if completed else "not_ready",
        "evaluation": evaluation_output,
        "answers": answers,
    }


@router.post("/evaluations/{evaluation_id}/practice", response_model=PracticeOutput, status_code=status.HTTP_201_CREATED)
async def create_practice(
    evaluation_id: str,
    payload: PracticeCreate,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(db_session),
) -> PracticeAttempt:
    evaluation = await owned_evaluation(evaluation_id, user, session)
    conversation = Conversation(user_id=user.id, topic="Coach practice", mode="practice")
    session.add(conversation)
    await session.flush()
    attempt = PracticeAttempt(
        evaluation_id=evaluation.id,
        conversation_id=conversation.id,
        user_id=user.id,
        skill=payload.skill,
        prompt=payload.prompt,
        target_duration_seconds=payload.target_duration_seconds,
    )
    session.add(attempt)
    await session.commit()
    await session.refresh(attempt)
    return attempt


@router.get("/practice/{attempt_id}", response_model=PracticeOutput)
async def get_practice(
    attempt_id: str,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(db_session),
) -> PracticeAttempt:
    attempt = await session.scalar(
        select(PracticeAttempt).where(PracticeAttempt.id == attempt_id, PracticeAttempt.user_id == user.id)
    )
    if not attempt:
        raise HTTPException(status_code=404, detail="Practice attempt not found")
    return attempt
