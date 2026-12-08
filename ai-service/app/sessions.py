"""Server-side session memory with a time-to-live.

A session's conversation state (history + current case) is saved after every turn and
expires after SESSION_TTL_SECONDS of inactivity.
"""

import copy
import json
import logging
import threading
import time

log = logging.getLogger("ai_service.sessions")


class InMemorySessionStore:
    kind = "memory"

    def __init__(self, ttl_seconds: int = 1800, clock=time.monotonic):
        self.ttl = ttl_seconds
        self._clock = clock
        self._data: dict[str, tuple[float, dict]] = {}
        self._lock = threading.Lock()

    def get(self, session_id: str) -> dict | None:
        with self._lock:
            entry = self._data.get(session_id)
            if entry is None or entry[0] <= self._clock():
                self._data.pop(session_id, None)
                return None
            return copy.deepcopy(entry[1])

    def save(self, session_id: str, state: dict) -> None:
        with self._lock:
            self._data[session_id] = (self._clock() + self.ttl, copy.deepcopy(state))

    def delete(self, session_id: str) -> None:
        with self._lock:
            self._data.pop(session_id, None)

    def ping(self) -> bool:
        return True


class RedisSessionStore:
    """Sessions in Redis (shared across ai-service replicas, survives restarts). Keys expire after the TTL."""

    kind = "redis"
    PREFIX = "session:"

    def __init__(self, client, ttl_seconds: int = 1800):
        self.client = client
        self.ttl = ttl_seconds

    def get(self, session_id: str) -> dict | None:
        raw = self.client.get(self.PREFIX + session_id)
        if raw is None:
            return None
        self.client.expire(self.PREFIX + session_id, self.ttl)  # sliding expiry on read
        return json.loads(raw)

    def save(self, session_id: str, state: dict) -> None:
        self.client.setex(self.PREFIX + session_id, self.ttl, json.dumps(state))

    def delete(self, session_id: str) -> None:
        self.client.delete(self.PREFIX + session_id)

    def ping(self) -> bool:
        try:
            return bool(self.client.ping())
        except Exception:
            return False


class FallbackSessionStore:
    """Use Redis; if a Redis call fails, log it and use the in-memory store instead.

    Sessions saved during an outage live only in this process until Redis is back.
    """

    def __init__(self, primary: RedisSessionStore, fallback: InMemorySessionStore):
        self.primary, self.fallback = primary, fallback
        self.degraded = False

    @property
    def kind(self) -> str:
        return "redis (degraded: using memory)" if self.degraded else "redis"

    def _try(self, op: str, *args):
        try:
            result = getattr(self.primary, op)(*args)
            if self.degraded:
                log.info("redis_recovered")
            self.degraded = False
            return result, True
        except Exception as exc:  # redis.RedisError, connection errors
            if not self.degraded:
                log.warning("redis_unavailable_falling_back_to_memory", extra={"error": str(exc)})
            self.degraded = True
            return None, False

    def get(self, session_id: str) -> dict | None:
        result, ok = self._try("get", session_id)
        if ok and result is not None:
            return result
        return self.fallback.get(session_id)

    def save(self, session_id: str, state: dict) -> None:
        _, ok = self._try("save", session_id, state)
        if not ok:
            self.fallback.save(session_id, state)

    def delete(self, session_id: str) -> None:
        self._try("delete", session_id)
        self.fallback.delete(session_id)

    def ping(self) -> bool:
        ok = self.primary.ping()
        self.degraded = not ok
        return True  # the service still works (on memory) when Redis is down


def build_store(redis_url: str | None, ttl_seconds: int, client=None):
    """Redis when REDIS_URL is set and reachable; otherwise in-memory (with a warning)."""
    memory = InMemorySessionStore(ttl_seconds)
    if not redis_url and client is None:
        log.info("session_store_memory", extra={"reason": "REDIS_URL not set"})
        return memory
    try:
        if client is None:
            import redis
            client = redis.Redis.from_url(redis_url, socket_connect_timeout=1, socket_timeout=1)
        client.ping()
    except Exception as exc:
        log.warning("session_store_memory", extra={"reason": f"Redis unreachable: {exc}"})
        return memory
    return FallbackSessionStore(RedisSessionStore(client, ttl_seconds), memory)
