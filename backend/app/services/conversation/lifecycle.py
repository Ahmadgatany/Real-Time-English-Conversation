import asyncio
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload

from app.db.models import Conversation, SessionStat

MAX_GENERAL_SESSION_SECONDS = 20 * 60
_general_finalization_locks: dict[str, asyncio.Lock] = {}


def general_finalization_lock(conversation_id: str) -> asyncio.Lock:
    return _general_finalization_locks.setdefault(conversation_id, asyncio.Lock())


def general_elapsed_seconds(conversation: Conversation, now: datetime | None = None) -> int:
    return general_elapsed_since(conversation.started_at, now)


def general_elapsed_since(started_at: datetime, now: datetime | None = None) -> int:
    if started_at.tzinfo is None:
        started_at = started_at.replace(tzinfo=UTC)
    ended_at = now or datetime.now(UTC)
    if ended_at.tzinfo is None:
        ended_at = ended_at.replace(tzinfo=UTC)
    elapsed = max(0, int((ended_at - started_at).total_seconds()))
    return min(MAX_GENERAL_SESSION_SECONDS, elapsed)


def general_remaining_seconds(conversation: Conversation, now: datetime | None = None) -> float:
    return general_remaining_since(conversation.started_at, now)


def general_remaining_since(started_at: datetime, now: datetime | None = None) -> float:
    if started_at.tzinfo is None:
        started_at = started_at.replace(tzinfo=UTC)
    current = now or datetime.now(UTC)
    if current.tzinfo is None:
        current = current.replace(tzinfo=UTC)
    elapsed = max(0.0, (current - started_at).total_seconds())
    return max(0.0, MAX_GENERAL_SESSION_SECONDS - elapsed)


def finalize_general_conversation_record(
    conversation: Conversation, session: AsyncSession, now: datetime | None = None
) -> Conversation:
    if conversation.ended_at is not None:
        return conversation
    ended_at = now or datetime.now(UTC)
    if ended_at.tzinfo is None:
        ended_at = ended_at.replace(tzinfo=UTC)
    conversation.ended_at = ended_at
    conversation.duration_seconds = general_elapsed_seconds(conversation, ended_at)
    user_messages = [message for message in conversation.messages if message.role == "user"]
    word_count = sum(len(message.text.split()) for message in user_messages)
    turns = len(user_messages)
    conversation.summary = (
        f"A short {conversation.topic} session."
        if not turns
        else f"You explored {conversation.topic} across {turns} user turns and {word_count} words."
    )
    conversation.feedback = {
        "strengths": ["You kept the conversation moving." if turns else "Start with a short sentence."],
        "observations": ["You practiced expressing your ideas in English."],
        "mistakes": [],
    }
    stat = conversation.statistics or SessionStat(conversation_id=conversation.id)
    stat.user_turns = turns
    stat.assistant_turns = sum(message.role == "assistant" for message in conversation.messages)
    stat.word_count = word_count
    session.add(stat)
    return conversation


async def finalize_general_conversation(
    session_factory: async_sessionmaker[AsyncSession], conversation_id: str
) -> Conversation | None:
    async with general_finalization_lock(conversation_id):
        async with session_factory() as session:
            conversation = await session.scalar(
                select(Conversation)
                .where(Conversation.id == conversation_id)
                .options(selectinload(Conversation.messages), selectinload(Conversation.statistics))
                .with_for_update()
            )
            if conversation is None or conversation.mode != "general":
                return conversation
            finalize_general_conversation_record(conversation, session)
            await session.commit()
            await session.refresh(conversation)
            return conversation
