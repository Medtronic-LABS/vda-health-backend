"""Redis access, ported from src/redis/redis.service.ts. Key formats are identical so both backends can share Redis.

Note: acquire_lock/release_lock prefix "lock:" themselves, and callers already pass keys starting with "lock:",
so the stored key is "lock:lock:...". That is what the old backend writes; keep it.
"""

from __future__ import annotations

import contextlib
import logging

from redis.asyncio import Redis

from app.core.config import Settings

logger = logging.getLogger("RedisService")

_RELEASE_SCRIPT = """
      if redis.call("get", KEYS[1]) == ARGV[1] then
        return redis.call("del", KEYS[1])
      else
        return 0
      end
    """
_RATE_SCRIPT = """
      local current = redis.call("incr", KEYS[1])
      if current == 1 then
        redis.call("expire", KEYS[1], ARGV[1])
      end
      return current
    """


class RedisService:
    def __init__(self, settings: Settings) -> None:
        self.client: Redis = Redis(
            host=settings.redis_host,
            port=settings.redis_port,
            password=settings.redis_password or None,
            decode_responses=True,
            socket_connect_timeout=5,
        )

    async def ping(self) -> str:
        return "PONG" if await self.client.ping() else ""

    async def get(self, key: str) -> str | None:
        value = await self.client.get(key)
        return value.decode() if isinstance(value, bytes) else value

    async def set(self, key: str, value: str, ttl_seconds: int | None = None) -> None:
        if ttl_seconds:
            await self.client.set(key, value, ex=ttl_seconds)
        else:
            await self.client.set(key, value)

    async def delete(self, key: str) -> None:
        await self.client.delete(key)

    async def incr(self, key: str) -> int:
        return int(await self.client.incr(key))

    async def ttl(self, key: str) -> int:
        return int(await self.client.ttl(key))

    async def expire(self, key: str, seconds: int) -> int:
        return int(await self.client.expire(key, seconds))

    async def acquire_lock(self, key: str, owner_token: str, ttl_seconds: int) -> bool:
        return bool(await self.client.set(f"lock:{key}", owner_token, ex=ttl_seconds, nx=True))

    async def release_lock(self, key: str, owner_token: str) -> bool:
        result = await self.client.eval(_RELEASE_SCRIPT, 1, f"lock:{key}", owner_token)
        return int(result) == 1

    async def increment_rate_limit(self, key: str, window_seconds: int) -> int:
        result = await self.client.eval(_RATE_SCRIPT, 1, f"ratelimit:{key}", str(window_seconds))
        return int(result)

    async def close(self) -> None:
        logger.info("Disconnecting from Redis...")
        with contextlib.suppress(Exception):  # mirrors the old shutdown, which ignores errors
            await self.client.aclose()


_redis: RedisService | None = None


def init_redis(settings: Settings) -> RedisService:
    global _redis
    _redis = RedisService(settings)
    return _redis


def get_redis() -> RedisService:
    assert _redis is not None, "redis not initialised"
    return _redis
