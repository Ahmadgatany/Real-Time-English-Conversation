import asyncio
from datetime import UTC, datetime

from fastapi import APIRouter, Body, Depends, HTTPException, Response, status
from fastapi.responses import JSONResponse
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.deps import current_user, db_session
from app.api.schemas import (
    ConversationCreate,
    ConversationDetail,
    ConversationOutput,
    EndConversationInput,
    TopicOutput,
)
from app.db.models import Conversation, PracticeAttempt, SessionStat, User
from app.services.benchmark_exports import append_turn, get_document
from app.services.evaluation.engine import EvaluationEngine
from app.services.conversation.lifecycle import (
    MAX_GENERAL_SESSION_SECONDS,
    finalize_general_conversation_record,
    general_finalization_lock,
    general_elapsed_seconds,
)

router = APIRouter(prefix="/api", tags=["conversations"])
_ielts_creation_locks: dict[str, asyncio.Lock] = {}
_ielts_termination_locks: dict[str, asyncio.Lock] = {}

TOPICS = [
    {"id": "daily-life", "title": "Daily life", "description": "Talk about routines, habits, and small wins.", "prompt": "What has a normal day looked like for you recently?"},
    {"id": "travel", "title": "Travel", "description": "Share places, plans, and memorable moments.", "prompt": "Where would you love to travel next, and why?"},
    {"id": "work-study", "title": "Work or study", "description": "Discuss goals, challenges, and what keeps you curious.", "prompt": "What are you working on or learning these days?"},
    {"id": "food-culture", "title": "Food and culture", "description": "Compare tastes, traditions, and favorite places.", "prompt": "What food reminds you of home?"},
]


@router.get("/topics", response_model=list[TopicOutput])
async def topics() -> list[dict[str, str]]:
    return TOPICS


@router.post("/conversations", response_model=ConversationOutput, status_code=status.HTTP_201_CREATED)
async def create_conversation(
    payload: ConversationCreate,
    response: Response,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(db_session),
) -> Conversation:
    if payload.mode == "ielts":
        lock = _ielts_creation_locks.setdefault(user.id, asyncio.Lock())
        async with lock:
            # Serialize creation across workers on the durable user row.
            await session.scalar(select(User).where(User.id == user.id).with_for_update())
            active = await session.scalar(
                select(Conversation)
                .where(
                    Conversation.user_id == user.id,
                    Conversation.mode == "ielts",
                    Conversation.ended_at.is_(None),
                )
                .order_by(desc(Conversation.started_at))
            )
            requested_config = payload.exam_config.model_dump()
            if active:
                if active.exam_config == requested_config:
                    response.status_code = status.HTTP_200_OK
                    return active
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="An IELTS session is already active. Resume or end it before starting another.",
                )
            return await _save_conversation(payload, user, session)
    return await _save_conversation(payload, user, session)


async def _save_conversation(
    payload: ConversationCreate, user: User, session: AsyncSession
) -> Conversation:
    conversation = Conversation(
        user_id=user.id,
        topic=payload.topic.strip() or "Free Conversation",
        mode=payload.mode,
        exam_config=payload.exam_config.model_dump() if payload.mode == "ielts" and payload.exam_config else None,
    )
    session.add(conversation)
    await session.commit()
    await session.refresh(conversation)
    return conversation


@router.get("/conversations/active-ielts", response_model=ConversationOutput | None)
async def active_ielts_conversation(
    user: User = Depends(current_user),
    session: AsyncSession = Depends(db_session),
) -> Conversation | None:
    return await session.scalar(
        select(Conversation)
        .where(
            Conversation.user_id == user.id,
            Conversation.mode == "ielts",
            Conversation.ended_at.is_(None),
        )
        .order_by(desc(Conversation.started_at))
    )


@router.get("/conversations/active-general", response_model=ConversationOutput | None)
async def active_general_conversation(
    user: User = Depends(current_user),
    session: AsyncSession = Depends(db_session),
) -> Conversation | None:
    conversation = await session.scalar(
        select(Conversation)
        .where(
            Conversation.user_id == user.id,
            Conversation.mode == "general",
            Conversation.ended_at.is_(None),
        )
        .order_by(desc(Conversation.started_at))
    )
    if conversation is None:
        return None
    if general_elapsed_seconds(conversation) < MAX_GENERAL_SESSION_SECONDS:
        return conversation
    async with general_finalization_lock(conversation.id):
        conversation = await session.scalar(
            select(Conversation)
            .where(Conversation.id == conversation.id)
            .options(selectinload(Conversation.messages), selectinload(Conversation.statistics))
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if conversation and conversation.ended_at is None:
            finalize_general_conversation_record(conversation, session)
            await session.commit()
        return None


@router.get("/conversations", response_model=list[ConversationOutput])
async def list_conversations(
    user: User = Depends(current_user), session: AsyncSession = Depends(db_session)
) -> list[Conversation]:
    result = await session.scalars(
        select(Conversation).where(Conversation.user_id == user.id).order_by(desc(Conversation.started_at))
    )
    return list(result)


async def owned_conversation(conversation_id: str, user: User, session: AsyncSession) -> Conversation:
    conversation = await session.scalar(
        select(Conversation)
        .where(Conversation.id == conversation_id, Conversation.user_id == user.id)
        .options(selectinload(Conversation.messages), selectinload(Conversation.statistics))
        .execution_options(populate_existing=True)
    )
    if not conversation:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return conversation


@router.get("/conversations/{conversation_id}", response_model=ConversationDetail)
async def get_conversation(
    conversation_id: str,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(db_session),
) -> Conversation:
    return await owned_conversation(conversation_id, user, session)


@router.post("/conversations/{conversation_id}/benchmark/turns")
async def append_benchmark_turn(
    conversation_id: str,
    payload: dict = Body(...),
    user: User = Depends(current_user),
    session: AsyncSession = Depends(db_session),
) -> dict:
    await owned_conversation(conversation_id, user, session)
    return await append_turn(conversation_id, payload, session)


@router.get("/conversations/{conversation_id}/benchmark")
async def benchmark_document(
    conversation_id: str,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(db_session),
) -> dict | None:
    await owned_conversation(conversation_id, user, session)
    return await get_document(conversation_id, session)


@router.get("/conversations/{conversation_id}/benchmark/download")
async def download_benchmark_document(
    conversation_id: str,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(db_session),
) -> JSONResponse:
    await owned_conversation(conversation_id, user, session)
    document = await get_document(conversation_id, session)
    if document is None:
        raise HTTPException(status_code=404, detail="Benchmark export not found")
    return JSONResponse(
        document,
        headers={"Content-Disposition": f'attachment; filename="benchmark-{conversation_id}.json"'},
    )


@router.delete("/conversations/{conversation_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_conversation(
    conversation_id: str,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(db_session),
) -> None:
    conversation = await owned_conversation(conversation_id, user, session)
    if conversation.mode == "ielts" and conversation.ended_at is None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="End the active IELTS session before deleting it")
    await session.delete(conversation)
    await session.commit()


@router.post("/conversations/{conversation_id}/end", response_model=ConversationDetail)
async def end_conversation(
    conversation_id: str,
    payload: EndConversationInput,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(db_session),
) -> Conversation:
    conversation = await owned_conversation(conversation_id, user, session)
    if conversation.mode == "ielts":
        lock = _ielts_termination_locks.setdefault(conversation_id, asyncio.Lock())
        async with lock:
            conversation = await owned_conversation(conversation_id, user, session)
            return await _end_owned_conversation(conversation, payload, session)
    return await _end_owned_conversation(conversation, payload, session)


async def _end_owned_conversation(
    conversation: Conversation, payload: EndConversationInput, session: AsyncSession
) -> Conversation:
    if conversation.mode == "general":
        async with general_finalization_lock(conversation.id):
            conversation = await session.scalar(
                select(Conversation)
                .where(Conversation.id == conversation.id)
                .options(selectinload(Conversation.messages), selectinload(Conversation.statistics))
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if conversation is None:
                raise HTTPException(status_code=404, detail="Conversation not found")
            if conversation.ended_at is not None:
                return conversation
            finalize_general_conversation_record(conversation, session)
            await session.commit()
            await session.refresh(conversation)
            return conversation
    if conversation.mode == "ielts":
        locked_conversation = await session.scalar(
            select(Conversation)
            .where(Conversation.id == conversation.id)
            .options(selectinload(Conversation.messages), selectinload(Conversation.statistics))
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if locked_conversation is None:
            raise HTTPException(status_code=404, detail="Conversation not found")
        conversation = locked_conversation
    if conversation.mode == "ielts" and conversation.ended_at is not None:
        completed = bool((conversation.feedback or {}).get("completed"))
        if not completed or conversation.statistics is not None:
            return conversation
    conversation.ended_at = datetime.now(UTC)
    conversation.duration_seconds = payload.duration_seconds
    user_messages = [message for message in conversation.messages if message.role == "user"]
    word_count = sum(len(message.text.split()) for message in user_messages)
    if conversation.mode == "practice":
        attempt = await session.scalar(
            select(PracticeAttempt).where(PracticeAttempt.conversation_id == conversation.id)
        )
        if attempt:
            result = await EvaluationEngine().evaluate(
                [{"role": message.role, "text": message.text} for message in conversation.messages],
                payload.duration_seconds,
            )
            previous = await session.scalar(
                select(PracticeAttempt)
                .where(
                    PracticeAttempt.evaluation_id == attempt.evaluation_id,
                    PracticeAttempt.id != attempt.id,
                )
                .order_by(desc(PracticeAttempt.created_at))
            )
            attempt.transcript = " ".join(message.text for message in user_messages)
            attempt.metrics = result.scores
            attempt.comparison = EvaluationEngine.compare_attempts(
                previous.metrics if previous else {}, result.scores
            )
        conversation.summary = "Coach practice completed."
        conversation.feedback = {"practice": True}
    elif conversation.mode == "ielts":
        completed = bool((conversation.feedback or {}).get("completed"))
        conversation.summary = conversation.summary or ("IELTS Speaking session completed." if completed else "IELTS Speaking session ended early.")
        if not completed:
            conversation.feedback = {"exam": (conversation.exam_state or {}).get("state"), "completed": False}
    else:
        conversation.summary = _summary(conversation.topic, len(user_messages), word_count)
        conversation.feedback = {
            "strengths": ["You kept the conversation moving." if user_messages else "Start with a short sentence."],
            "observations": ["You practiced expressing your ideas in English."],
            "mistakes": [],
        }
    stat = conversation.statistics or SessionStat(conversation_id=conversation.id)
    stat.user_turns = len(user_messages)
    stat.assistant_turns = sum(message.role == "assistant" for message in conversation.messages)
    stat.word_count = word_count
    session.add(stat)
    await session.commit()
    await session.refresh(conversation)
    return conversation


def _summary(topic: str, turns: int, words: int) -> str:
    if not turns:
        return f"A short {topic} session."
    return f"You explored {topic} across {turns} user turns and {words} words."
