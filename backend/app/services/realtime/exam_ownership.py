import asyncio
from uuid import uuid4

from redis.exceptions import RedisError

_RENEW_SCRIPT = """
if redis.call('get', KEYS[1]) == ARGV[1] then
  return redis.call('expire', KEYS[1], ARGV[2])
end
return 0
"""
_RELEASE_SCRIPT = """
if redis.call('get', KEYS[1]) == ARGV[1] then
  return redis.call('del', KEYS[1])
end
return 0
"""


class RedisExamOwnership:
    """Expiring, token-checked ownership lease for one IELTS WebSocket controller."""

    lease_seconds = 30
    renewal_seconds = 8

    def __init__(self, redis, conversation_id: str) -> None:
        self.redis = redis
        self.key = f"ielts:owner:{conversation_id}"
        self.token = uuid4().hex

    async def acquire(self) -> bool:
        return bool(await self.redis.set(self.key, self.token, nx=True, ex=self.lease_seconds))

    async def renew(self) -> bool:
        return bool(await self.redis.eval(_RENEW_SCRIPT, 1, self.key, self.token, self.lease_seconds))

    async def release(self) -> None:
        await self.redis.eval(_RELEASE_SCRIPT, 1, self.key, self.token)

    async def monitor(self, websocket) -> None:
        while True:
            await asyncio.sleep(self.renewal_seconds)
            try:
                if not await self.renew():
                    await websocket.close(code=4410)
                    return
            except (RedisError, OSError, TimeoutError):
                # A controller that cannot renew must stop accepting session input.
                try:
                    await websocket.close(code=1013)
                except (RuntimeError, OSError):
                    pass
                return
