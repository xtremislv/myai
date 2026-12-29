"""Limits how many runs may hold the GPU at once.

Quotas limit requests per minute. This limits requests in progress, so a few slow ones
from one department or person can't queue up everyone else on a single GPU. A request
over the limit is turned away straight away instead of waiting.

Same pattern as quota.py: Redis shared across replicas, with per-process counting when
Redis is down, so an outage degrades to weaker limits rather than none.
"""
from __future__ import annotations

import logging
import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache
from typing import Protocol

logger = logging.getLogger(__name__)

# A crashed process can't release its slots, so each holder's place expires on its own; a run still going renews its
# place, however long it takes.
SLOT_TTL_SECONDS = 300
RENEW_SECONDS = 60


class SlotBackend(Protocol):
    def acquire(self, key: str, limit: int, holder: str) -> bool: ...

    def renew(self, key: str, holder: str) -> None: ...

    def release(self, key: str, holder: str) -> None: ...


class InMemorySlots:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._held: dict[str, set[str]] = {}

    def acquire(self, key: str, limit: int, holder: str) -> bool:
        with self._lock:
            held = self._held.setdefault(key, set())
            if len(held) >= limit:
                return False
            held.add(holder)
            return True

    def renew(self, key: str, holder: str) -> None:
        pass  # gone with the process: nothing expires

    def release(self, key: str, holder: str) -> None:
        with self._lock:
            held = self._held.get(key, set())
            held.discard(holder)
            if not held:
                self._held.pop(key, None)


# Each holder's place, scored with when it expires (Redis's own clock). One step, so the last place goes to one.
_ACQUIRE = """
local now = tonumber(redis.call('TIME')[1])
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now)
if redis.call('ZCARD', KEYS[1]) >= tonumber(ARGV[1]) then return 0 end
redis.call('ZADD', KEYS[1], now + tonumber(ARGV[2]), ARGV[3])
redis.call('EXPIRE', KEYS[1], ARGV[2])
return 1
"""
_RENEW = """
local now = tonumber(redis.call('TIME')[1])
redis.call('ZADD', KEYS[1], now + tonumber(ARGV[1]), ARGV[2])
redis.call('EXPIRE', KEYS[1], ARGV[1])
return 1
"""


class RedisSlots:
    """A set of holders, not a counter: a counter that expired during a long run let others in, and that run's
    release then took away someone else's place (audit 2026-12-29)."""

    def __init__(self, client) -> None:
        self._r = client

    @staticmethod
    def _name(key: str) -> str:
        return f"slots2:{key}"  # "slots:" held the old counters

    def acquire(self, key: str, limit: int, holder: str) -> bool:
        return bool(self._r.eval(_ACQUIRE, 1, self._name(key), limit, SLOT_TTL_SECONDS, holder))

    def renew(self, key: str, holder: str) -> None:
        self._r.eval(_RENEW, 1, self._name(key), SLOT_TTL_SECONDS, holder)

    def release(self, key: str, holder: str) -> None:
        self._r.zrem(self._name(key), holder)


class ConcurrencyLimiter:
    def __init__(self, primary: SlotBackend, fallback: SlotBackend | None = None) -> None:
        self._primary = primary
        self._fallback = fallback or primary

    @staticmethod
    def _keep(backend: SlotBackend, key: str, holder: str, ended: threading.Event) -> None:
        while not ended.wait(RENEW_SECONDS):
            try:
                backend.renew(key, holder)
            except Exception:  # noqa: BLE001 - tried again in a minute, well before it expires
                logger.warning("could not renew a concurrency slot")

    @contextmanager
    def slot(self, key: str, limit: int) -> Iterator[bool]:
        """Yields whether a slot was free. It is given back on the way out, to the same
        backend that gave it, even if Redis went down in between."""
        backend, holder = self._primary, uuid.uuid4().hex
        try:
            free = backend.acquire(key, limit, holder)
        except Exception:  # noqa: BLE001
            logger.warning("concurrency backend unavailable; using in-process limits")
            backend = self._fallback
            free = backend.acquire(key, limit, holder)
        ended = threading.Event()
        if free:
            threading.Thread(target=self._keep, args=(backend, key, holder, ended), daemon=True, name="slot").start()
        try:
            yield free
        finally:
            ended.set()
            if free:
                try:
                    backend.release(key, holder)
                except Exception:  # noqa: BLE001 - the count expires on its own
                    logger.warning("could not release a concurrency slot")


@lru_cache
def default_concurrency() -> ConcurrencyLimiter:
    import redis

    from app.config import get_settings

    client = redis.Redis.from_url(
        get_settings().redis_url, socket_connect_timeout=0.25, socket_timeout=0.25
    )
    return ConcurrencyLimiter(RedisSlots(client), InMemorySlots())
