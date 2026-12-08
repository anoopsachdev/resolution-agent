"""Structured JSON logs (with the request ID from the gateway) and in-process metrics."""

import contextvars
import json
import logging
import sys
import threading
import time
from collections import Counter, deque

request_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar("request_id", default=None)

_RESERVED = set(vars(logging.makeLogRecord({}))) | {"message", "asctime"}


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        out = {
            "time": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created)) + f".{int(record.msecs):03d}Z",
            "level": record.levelname.lower(),
            "service": "ai-service",
            "logger": record.name,
            "msg": record.getMessage(),
        }
        rid = request_id_var.get()
        if rid:
            out["request_id"] = rid
        out.update({k: v for k, v in vars(record).items() if k not in _RESERVED and not k.startswith("_")})
        if record.exc_info:
            out["exc"] = self.formatException(record.exc_info)
        return json.dumps(out, default=str)


def configure_logging(level: str = "INFO") -> None:
    root = logging.getLogger()
    if any(isinstance(h.formatter, JsonFormatter) for h in root.handlers):
        return
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root.addHandler(handler)
    root.setLevel(level)


def _percentile(sorted_values: list[float], p: float) -> float:
    if not sorted_values:
        return 0.0
    k = min(len(sorted_values) - 1, max(0, round(p / 100 * (len(sorted_values) - 1))))
    return sorted_values[k]


class Metrics:
    """Counters plus latency over the last `window` requests. Exposed at GET /metrics as JSON."""

    def __init__(self, window: int = 1000):
        self._lock = threading.Lock()
        self.started = time.time()
        self.requests = Counter()      # "POST /v1/chat 200" -> n
        self.latency = deque(maxlen=window)
        self.turns = Counter()         # resolved / awaiting / failed
        self.resolutions = Counter()   # exchange / refund / none
        self.tool_calls = Counter()    # "lookup_order:success" -> n
        self.errors = Counter()        # error code -> n
        self.escalations = 0

    def record_request(self, method: str, path: str, status: int, ms: float) -> None:
        with self._lock:
            self.requests[f"{method} {path} {status}"] += 1
            self.latency.append(ms)

    def record_turn(self, turn) -> None:
        with self._lock:
            self.turns[turn.status] += 1
            self.resolutions[turn.resolution] += 1
            for t in turn.tools_used:
                self.tool_calls[f"{t['name']}:{t['status']}"] += 1
            if turn.escalation_ticket:
                self.escalations += 1

    def record_error(self, code: str) -> None:
        with self._lock:
            self.errors[code] += 1

    def snapshot(self) -> dict:
        with self._lock:
            lat = sorted(self.latency)
            return {
                "uptime_seconds": round(time.time() - self.started, 1),
                "requests": dict(self.requests),
                "latency_ms": {"count": len(lat), "avg": round(sum(lat) / len(lat), 2) if lat else 0.0,
                               "p50": round(_percentile(lat, 50), 2), "p95": round(_percentile(lat, 95), 2),
                               "max": round(lat[-1], 2) if lat else 0.0},
                "turns": dict(self.turns),
                "resolutions": dict(self.resolutions),
                "tool_calls": dict(self.tool_calls),
                "tool_calls_total": sum(self.tool_calls.values()),
                "escalations": self.escalations,
                "errors": dict(self.errors),
            }
