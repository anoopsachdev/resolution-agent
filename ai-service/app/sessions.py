"""Server-side session memory with a time-to-live.

A session's conversation state (history + current case) is saved after every turn and
expires after SESSION_TTL_SECONDS of inactivity.
"""

import copy
import threading
import time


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
