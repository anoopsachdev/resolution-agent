"""TTL cache for read-only tool calls.

Only lookup_order and check_inventory are cached, and only successful results
(an ORDER_NOT_FOUND today may exist tomorrow). Writes are never cached.
process_refund changes an order, so it invalidates that order's lookup entry.
"""

import copy
import threading
import time

CACHEABLE = frozenset({"lookup_order", "check_inventory"})
_KEY_FIELD = {"lookup_order": "order_id", "check_inventory": "item_id"}


class TTLCache:
    def __init__(self, ttl_seconds: float = 300.0, clock=time.monotonic):
        self.ttl = ttl_seconds
        self._clock = clock
        self._data = {}
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0

    @staticmethod
    def key(tool_name: str, args) -> tuple | None:
        if tool_name not in CACHEABLE or not isinstance(args, dict):
            return None
        value = args.get(_KEY_FIELD[tool_name])
        if not isinstance(value, str) or set(args) != {_KEY_FIELD[tool_name]}:
            return None  # let the dispatcher produce the validation error
        return (tool_name, value.strip().upper())

    def get(self, key):
        with self._lock:
            entry = self._data.get(key)
            if entry is None or entry[0] <= self._clock():
                self._data.pop(key, None)
                self.misses += 1
                return None
            self.hits += 1
            return copy.deepcopy(entry[1])

    def put(self, key, value: dict) -> None:
        with self._lock:
            self._data[key] = (self._clock() + self.ttl, copy.deepcopy(value))

    def invalidate(self, key) -> None:
        with self._lock:
            self._data.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._data.clear()
            self.hits = self.misses = 0

    @property
    def hit_rate(self) -> float:
        total = self.hits + self.misses
        return self.hits / total if total else 0.0


def cached_dispatch(cache: TTLCache, dispatch_fn, tool_name: str, args) -> dict:
    """Dispatch through the cache. The dispatcher's whitelist and validation still run on misses."""
    key = cache.key(tool_name, args)
    if key is not None:
        hit = cache.get(key)
        if hit is not None:
            return hit
    result = dispatch_fn(tool_name, args)
    if key is not None and result.get("status") == "success":
        cache.put(key, result)
    if tool_name == "process_refund" and result.get("status") == "success":
        cache.invalidate(("lookup_order", result["order_id"].upper()))
    return result
