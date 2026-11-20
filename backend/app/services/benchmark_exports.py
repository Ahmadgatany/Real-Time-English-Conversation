"""Atomic cumulative benchmark documents stored with the conversation database."""

import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BenchmarkDocument

PROJECT_ROOT = Path(__file__).resolve().parents[3]
LEGACY_EXPORTS_DIR = PROJECT_ROOT / "benchmarks" / "latency" / "runs"


def _require_uuid(value: Any, label: str) -> str:
    try:
        return str(UUID(value))
    except (ValueError, AttributeError, TypeError) as error:
        raise HTTPException(status_code=400, detail=f"A valid {label} is required") from error


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _legacy_document(conversation_id: str) -> dict[str, Any] | None:
    candidates: list[dict[str, Any]] = []
    for path in LEGACY_EXPORTS_DIR.glob(f"benchmark-{conversation_id}-*.json"):
        try:
            item = json.loads(path.read_text(encoding="utf-8"))
            if item.get("metadata", {}).get("session_id") == conversation_id:
                candidates.append(item)
        except (OSError, json.JSONDecodeError, AttributeError):
            continue
    if not candidates:
        return None
    legacy = max(
        candidates,
        key=lambda item: (len(item.get("completed_turns", [])), item.get("generated_at", "")),
    )
    turns = legacy.get("completed_turns")
    metadata = legacy.get("metadata")
    if not isinstance(turns, list) or not isinstance(metadata, dict):
        return None
    try:
        capture_id = _require_uuid(metadata.get("capture_id"), "capture ID")
        export_id = _require_uuid(metadata.get("export_id"), "export ID")
    except HTTPException:
        return None
    return {
        **legacy,
        "schema_version": legacy.get("schema_version", 2),
        "conversation_id": conversation_id,
        "metadata": {**metadata, "session_id": conversation_id, "capture_id": capture_id, "export_id": export_id, "completed_turns": len(turns)},
        "completed_turns": turns,
        "turn_ids": [f"legacy-{index}" for index in range(len(turns))],
        "turn_timestamps": legacy.get("turn_timestamps") if isinstance(legacy.get("turn_timestamps"), list) else [None] * len(turns),
        "updated_at": legacy.get("generated_at"),
    }


async def get_document(conversation_id: str, session: AsyncSession) -> dict[str, Any] | None:
    row = await session.get(BenchmarkDocument, conversation_id)
    if row:
        return row.document
    legacy = _legacy_document(conversation_id)
    if legacy is None:
        return None
    session.add(BenchmarkDocument(conversation_id=conversation_id, document=legacy, version=1))
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        row = await session.get(BenchmarkDocument, conversation_id)
        return row.document if row else None
    return legacy


async def append_turn(
    conversation_id: str,
    payload: dict[str, Any],
    session: AsyncSession,
) -> dict[str, Any]:
    incoming_conversation = _require_uuid(payload.get("conversation_id"), "conversation ID")
    if incoming_conversation != conversation_id:
        raise HTTPException(status_code=400, detail="Benchmark conversation ID does not match route")
    capture_id = _require_uuid(payload.get("capture_id"), "capture ID")
    export_id = _require_uuid(payload.get("export_id"), "export ID")
    turn_id = _require_uuid(payload.get("turn_id"), "turn ID")
    turn = payload.get("turn")
    metadata = payload.get("metadata")
    if not isinstance(turn, dict) or not isinstance(metadata, dict):
        raise HTTPException(status_code=400, detail="Benchmark turn and metadata are required")
    if metadata.get("session_id") != conversation_id:
        raise HTTPException(status_code=400, detail="Export session does not match conversation")

    for attempt in range(8):
        row = await session.get(BenchmarkDocument, conversation_id)
        if row is None:
            legacy = _legacy_document(conversation_id)
            if legacy is None:
                document = {
                    "schema_version": 2,
                    "conversation_id": conversation_id,
                    "generated_at": payload.get("generated_at") or _now(),
                    "metadata": {**metadata, "session_id": conversation_id, "capture_id": capture_id, "export_id": export_id},
                    "completed_turns": [],
                    "turn_ids": [],
                    "turn_timestamps": [],
                }
            else:
                document = legacy
            session.add(BenchmarkDocument(conversation_id=conversation_id, document=document, version=1))
            try:
                await session.commit()
            except IntegrityError:
                await session.rollback()
                continue
            continue

        document = row.document
        if document.get("capture_id", document.get("metadata", {}).get("capture_id")) != capture_id:
            raise HTTPException(status_code=409, detail="Capture ID does not match the saved conversation benchmark")
        if document.get("export_id", document.get("metadata", {}).get("export_id")) != export_id:
            raise HTTPException(status_code=409, detail="Export ID does not match the saved conversation benchmark")
        turn_ids = document.setdefault("turn_ids", [])
        turns = document.setdefault("completed_turns", [])
        if turn_id in turn_ids:
            index = turn_ids.index(turn_id)
            if turns[index] != turn:
                raise HTTPException(status_code=409, detail="Turn ID already exists with different measurements")
            return document

        updated = json.loads(json.dumps(document))
        updated["completed_turns"].append(turn)
        updated["turn_ids"].append(turn_id)
        updated.setdefault("turn_timestamps", []).append(payload.get("turn_timestamp") or _now())
        updated["updated_at"] = _now()
        updated["metadata"]["completed_turns"] = len(updated["completed_turns"])
        try:
            result = await session.execute(
                update(BenchmarkDocument)
                .where(
                    BenchmarkDocument.conversation_id == conversation_id,
                    BenchmarkDocument.version == row.version,
                )
                .values(document=updated, version=row.version + 1, updated_at=datetime.now(timezone.utc))
            )
            if result.rowcount == 1:
                await session.commit()
                return updated
            await session.rollback()
        except OperationalError:
            await session.rollback()
            await asyncio.sleep(0.01 * (attempt + 1))

    raise HTTPException(status_code=409, detail="Could not append benchmark turn after concurrent updates")
