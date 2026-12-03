"""Redis access: distributed locks, rate limits, short-lived caches and queues.

Production uses the Redis service (compose or ElastiCache). Tests and local
development use an in-process fake with the same API.
"""

from __future__ import annotations

import secrets
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from app.core.errors import AppError, ErrorCode

_RELEASE = "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) else return 0 end"


def make_redis(url: str) -> Any:
    if url:
        import redis

        return redis.Redis.from_url(url, decode_responses=True, socket_timeout=5, health_check_interval=30)
    import fakeredis

    return fakeredis.FakeRedis(decode_responses=True)


class KV:
    def __init__(self, client: Any, prefix: str = "ci:") -> None:
        self.r = client
        self.p = prefix

    def k(self, key: str) -> str:
        return self.p + key

    # -- locks ---------------------------------------------------------------
    @contextmanager
    def lock(self, name: str, ttl_s: int = 60, wait_s: float = 30.0) -> Iterator[None]:
        """Mutual exclusion across every API and worker process (SET NX PX + token-checked release)."""
        key, token = self.k("lock:" + name), secrets.token_hex(16)
        deadline = time.monotonic() + wait_s
        while not self.r.set(key, token, nx=True, px=ttl_s * 1000):
            if time.monotonic() > deadline:
                raise AppError(ErrorCode.UPSTREAM_UNAVAILABLE, "The data store is busy; please retry")
            time.sleep(0.05)
        try:
            yield
        finally:
            try:
                self.r.eval(_RELEASE, 1, key, token)
            except Exception:
                if self.r.get(key) == token:
                    self.r.delete(key)

    # -- counters / versions -------------------------------------------------
    def incr(self, key: str) -> int:
        return int(self.r.incr(self.k(key)))

    def get(self, key: str) -> str | None:
        v = self.r.get(self.k(key))
        return None if v is None else str(v)

    def set(self, key: str, value: str, ttl_s: int | None = None) -> None:
        self.r.set(self.k(key), value, ex=ttl_s)

    def set_if_absent(self, key: str, value: str, ttl_s: int) -> bool:
        return bool(self.r.set(self.k(key), value, nx=True, ex=ttl_s))

    def delete(self, key: str) -> None:
        self.r.delete(self.k(key))

    # -- rate limiting (fixed window per key) ----------------------------------
    def hit(self, key: str, limit: int, window_s: int = 60) -> None:
        bucket = self.k(f"rl:{key}:{int(time.time() // window_s)}")
        n = self.r.incr(bucket)
        if n == 1:
            self.r.expire(bucket, window_s + 1)
        if n > limit:
            raise AppError(ErrorCode.RATE_LIMITED, "Too many requests; please wait and try again", {"retry_after_s": window_s})

    # -- queues ----------------------------------------------------------------
    def push(self, queue: str, value: str, max_len: int = 100_000) -> None:
        q = self.k("q:" + queue)
        self.r.rpush(q, value)
        self.r.ltrim(q, -max_len, -1)

    def pop_all(self, queue: str, max_items: int = 5000) -> list[str]:
        q = self.k("q:" + queue)
        pipe = self.r.pipeline()
        pipe.lrange(q, 0, max_items - 1)
        pipe.ltrim(q, max_items, -1)
        items, _ = pipe.execute()
        return [str(i) for i in items]
