import asyncio
import time

from redis.exceptions import ConnectionError as RedisConnectionError

from app.services.realtime.exam_ownership import RedisExamOwnership


class FakeRedis:
    def __init__(self):
        self.values = {}
        self.lock = asyncio.Lock()

    async def set(self, key, token, *, nx, ex):
        async with self.lock:
            current = self.values.get(key)
            if current and current[1] > time.monotonic():
                return False if nx else None
            self.values[key] = (token, time.monotonic() + ex)
            return True

    async def eval(self, script, _key_count, key, token, *args):
        async with self.lock:
            current = self.values.get(key)
            if not current or current[1] <= time.monotonic():
                self.values.pop(key, None)
                return 0
            if current[0] != token:
                return 0
            if "expire" in script:
                self.values[key] = (token, time.monotonic() + int(args[0]))
                return 1
            del self.values[key]
            return 1


def test_redis_exam_ownership_allows_one_controller_and_token_safe_release():
    async def scenario():
        redis = FakeRedis()
        first = RedisExamOwnership(redis, "exam-1")
        second = RedisExamOwnership(redis, "exam-1")
        first_acquired, second_acquired = await asyncio.gather(first.acquire(), second.acquire())
        assert first_acquired != second_acquired
        winner, loser = (first, second) if first_acquired else (second, first)
        await loser.release()
        assert await winner.renew()
        await winner.release()
        assert await loser.acquire()

    asyncio.run(scenario())


def test_redis_exam_ownership_recovers_after_expired_lease():
    async def scenario():
        redis = FakeRedis()
        expired = RedisExamOwnership(redis, "exam-1")
        assert await expired.acquire()
        redis.values[expired.key] = (expired.token, time.monotonic() - 1)
        recovered = RedisExamOwnership(redis, "exam-1")
        assert await recovered.acquire()

    asyncio.run(scenario())


def test_redis_exam_ownership_closes_socket_when_renewal_loses_lease():
    async def scenario():
        redis = FakeRedis()
        owner = RedisExamOwnership(redis, "exam-1")
        owner.renewal_seconds = 0
        websocket = FakeWebSocket()
        await owner.monitor(websocket)
        assert websocket.close_code == 4410

    asyncio.run(scenario())


def test_redis_exam_ownership_fails_closed_when_redis_is_unavailable():
    async def scenario():
        class UnavailableRedis(FakeRedis):
            async def eval(self, *_args):
                raise RedisConnectionError("redis unavailable")

        owner = RedisExamOwnership(UnavailableRedis(), "exam-1")
        owner.renewal_seconds = 0
        websocket = FakeWebSocket()
        await owner.monitor(websocket)
        assert websocket.close_code == 1013

    asyncio.run(scenario())


class FakeWebSocket:
    def __init__(self):
        self.close_code = None

    async def close(self, code):
        self.close_code = code
