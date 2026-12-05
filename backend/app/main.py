import asyncio
import logging
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

from fastapi import FastAPI, WebSocket
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.api.auth import router as auth_router
from app.api.conversations import router as conversation_router
from app.api.evaluation import router as evaluation_router
from app.api.progress import router as progress_router
from app.core.config import get_settings
from app.core.limits import RateLimiter
from app.core.observability import metrics
from app.core.security import decode_access_token
from app.db.database import create_database
from app.db.migrations import run_database_migrations, verify_database_migrations
from app.db.models import Conversation
from app.services.ai.providers import GeminiProvider
from app.services.conversation.lifecycle import (
	MAX_GENERAL_SESSION_SECONDS,
	finalize_general_conversation,
	finalize_general_conversation_record,
	general_finalization_lock,
	general_elapsed_seconds,
)
from app.services.realtime.connection import RealtimeConnection
from app.services.realtime.exam_ownership import RedisExamOwnership
from app.services.sessions.manager import SessionManager

settings = get_settings()
logging.basicConfig(level=getattr(logging, settings.log_level.upper(), logging.INFO))
logger = logging.getLogger(__name__)
database_engine, session_factory = create_database(settings)
session_manager = SessionManager()
ai_provider = GeminiProvider(settings)
active_ielts_connections: set[str] = set()


@asynccontextmanager
async def lifespan(application: FastAPI):
	application.state.settings = settings
	application.state.session_factory = session_factory
	application.state.ai_provider = ai_provider
	application.state.rate_limiter = RateLimiter(settings.request_rate_limit, settings.request_rate_window_seconds)
	application.state.redis = None
	general_session_reaper: asyncio.Task[None] | None = None
	try:
		if settings.environment == "test":
			await run_database_migrations(database_engine)
		else:
			await verify_database_migrations(database_engine)
		try:
			import redis.asyncio as redis
			application.state.redis = redis.from_url(settings.redis_url, decode_responses=True)
			await asyncio.wait_for(application.state.redis.ping(), timeout=5.0)
		except Exception:  # noqa: BLE001 - Redis drivers expose different connection exceptions.
			if application.state.redis:
				await application.state.redis.aclose()
			application.state.redis = None
			if settings.environment == "production":
				raise RuntimeError("Redis must be reachable in production to coordinate IELTS session ownership") from None
		general_session_reaper = asyncio.create_task(_run_general_session_reaper())
		yield
	finally:
		if general_session_reaper:
			general_session_reaper.cancel()
			await asyncio.gather(general_session_reaper, return_exceptions=True)
		if application.state.redis:
			await application.state.redis.aclose()
		await database_engine.dispose()


async def _run_general_session_reaper() -> None:
	while True:
		try:
			cutoff = datetime.now(UTC) - timedelta(seconds=MAX_GENERAL_SESSION_SECONDS)
			async with session_factory() as session:
				result = await session.scalars(
					select(Conversation.id).where(
						Conversation.mode == "general",
						Conversation.ended_at.is_(None),
						Conversation.started_at <= cutoff,
					)
				)
				conversation_ids = list(result)
			for conversation_id in conversation_ids:
				await finalize_general_conversation(session_factory, conversation_id)
		except asyncio.CancelledError:
			raise
		except Exception:
			logger.exception("Could not finalize expired General Conversation sessions")
		await asyncio.sleep(5)


app = FastAPI(title="Real-Time English Conversation API", lifespan=lifespan)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(settings.allowed_hosts))
app.add_middleware(
	CORSMiddleware,
	allow_origins=settings.cors_origins,
	allow_credentials=True,
	allow_methods=["*"],
	allow_headers=["*"],
)
app.include_router(auth_router)
app.include_router(conversation_router)
app.include_router(evaluation_router)
app.include_router(progress_router)


def _websocket_origin_allowed(origin: str | None) -> bool:
	return settings.environment != "production" or not origin or origin in settings.cors_origins


@app.middleware("http")
async def request_limits(request, call_next):
	if request.url.path not in {"/health", "/metrics"}:
		limiter: RateLimiter = request.app.state.rate_limiter
		if not limiter.allow(request.client.host if request.client else "unknown"):
			metrics.increment("http.rate_limited")
			return JSONResponse({"detail": "Too many requests"}, status_code=429)
	response = await call_next(request)
	metrics.increment(f"http.{request.method}.{response.status_code}")
	return response


@app.get("/health")
async def health() -> dict[str, str]:
	redis_ok = app.state.redis is not None
	return {"status": "ok", "database": "ok", "redis": "ok" if redis_ok else "optional-unavailable"}


@app.get("/metrics")
async def metrics_endpoint() -> dict:
	return metrics.snapshot()


@app.websocket("/ws/conversation")
async def conversation_socket(websocket: WebSocket) -> None:
	if not _websocket_origin_allowed(websocket.headers.get("origin")):
		await websocket.close(code=4403)
		return
	limiter: RateLimiter = websocket.app.state.rate_limiter
	if not limiter.allow(websocket.client.host if websocket.client else "unknown"):
		await websocket.close(code=4429)
		return
	conversation = None
	general_session_ended = False
	token = websocket.cookies.get("access_token")
	conversation_id = websocket.query_params.get("conversation_id")
	if token and conversation_id:
		user_id = decode_access_token(token, settings)
		if user_id:
			async with session_factory() as session:
				conversation = await session.scalar(
					select(Conversation).where(
						Conversation.id == conversation_id,
						Conversation.user_id == user_id,
					).options(
						selectinload(Conversation.messages),
						selectinload(Conversation.statistics),
					)
				)
				if conversation and conversation.mode == "general":
					async with general_finalization_lock(conversation.id):
						conversation = await session.scalar(
							select(Conversation)
							.where(Conversation.id == conversation.id)
							.options(
								selectinload(Conversation.messages),
								selectinload(Conversation.statistics),
							)
							.with_for_update()
							.execution_options(populate_existing=True)
						)
						if conversation is None or conversation.ended_at is not None:
							general_session_ended = True
						elif general_elapsed_seconds(conversation) >= MAX_GENERAL_SESSION_SECONDS:
							finalize_general_conversation_record(conversation, session)
							await session.commit()
							general_session_ended = True
	if conversation_id and conversation is None:
		await websocket.close(code=4403)
		return
	if general_session_ended:
		await websocket.close(code=4412)
		return
	if conversation is None and websocket.query_params.get("mode", "general") == "ielts":
		await websocket.close(code=4403)
		return
	if conversation and conversation.mode == "ielts" and conversation.ended_at and not (conversation.feedback or {}).get("completed"):
		await websocket.close(code=4409)
		return
	if settings.require_websocket_auth and conversation is None:
		await websocket.close(code=4401)
		return
	claimed_exam_id = conversation.id if conversation and conversation.mode == "ielts" else None
	ownership = None
	if claimed_exam_id:
		redis = websocket.app.state.redis
		if redis:
			ownership = RedisExamOwnership(redis, claimed_exam_id)
			try:
				acquired = await ownership.acquire()
			except (RedisError, OSError, TimeoutError):
				logger.error("Unable to acquire IELTS session ownership")
				await websocket.close(code=1013)
				return
			if not acquired:
				await websocket.close(code=4410)
				return
		elif settings.environment == "production":
			await websocket.close(code=1013)
			return
		else:
			if claimed_exam_id in active_ielts_connections:
				await websocket.close(code=4410)
				return
			active_ielts_connections.add(claimed_exam_id)
	try:
		try:
			connection = RealtimeConnection(
				websocket,
				session_manager,
				ai_provider,
				mode=conversation.mode if conversation else websocket.query_params.get("mode", "general"),
				voice_mode=websocket.query_params.get("voice", "gemini"),
				persistent_conversation=conversation,
				session_factory=session_factory,
				redis=websocket.app.state.redis,
			)
		except (KeyError, TypeError, ValueError):
			logger.exception("Cannot resume invalid conversation session")
			await websocket.close(code=4409)
			return
		if ownership:
			run_task = asyncio.create_task(connection.run())
			monitor_task = asyncio.create_task(ownership.monitor(websocket))
			try:
				done, _ = await asyncio.wait(
					{run_task, monitor_task}, return_when=asyncio.FIRST_COMPLETED
				)
				if monitor_task in done and not run_task.done():
					run_task.cancel()
					await asyncio.gather(run_task, return_exceptions=True)
				else:
					await run_task
			finally:
				monitor_task.cancel()
				await asyncio.gather(monitor_task, return_exceptions=True)
		else:
			await connection.run()
	finally:
		if ownership:
			try:
				await ownership.release()
			except (RedisError, OSError, TimeoutError):
				logger.warning("Could not release IELTS session ownership; lease will expire")
		elif claimed_exam_id and claimed_exam_id in active_ielts_connections:
			active_ielts_connections.discard(claimed_exam_id)
