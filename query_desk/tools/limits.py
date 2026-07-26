"""Resource limits: query cost caps + rate limiting.

F7 — Query cost limits:
    Hard ceilings on rows returned and execution time, configurable per
    connection. Even if the LLM emits `LIMIT 1000000`, the executor caps the
    fetch at HARD_ROW_LIMIT and surfaces a truncation warning.

F8 — Rate limiting:
    Sliding-window limiter for DB queries (per connection) and LLM requests
    (global). Prevents a runaway agent loop or a tight retry cycle from
    hammering an external API or a production database.
"""

from __future__ import annotations

import time
from collections import deque
from threading import Lock
from typing import Any

# Hard ceilings that cannot be exceeded even with an explicit LIMIT in the SQL.
HARD_ROW_LIMIT = 50_000
HARD_TIMEOUT_S = 120

# Default per-connection soft limits (overridable via Connection.limits).
DEFAULT_MAX_ROWS = 5_000
DEFAULT_MAX_SECONDS = 30

# Rate-limit defaults.
DEFAULT_DB_RPM = 120  # DB queries per connection per minute
DEFAULT_LLM_RPM = 60  # LLM requests per minute (global)


class QueryCostConfig:
    """Per-connection cost limits."""

    def __init__(self, max_rows: int = DEFAULT_MAX_ROWS, max_seconds: int = DEFAULT_MAX_SECONDS):
        self.max_rows = min(max_rows, HARD_ROW_LIMIT)
        self.max_seconds = min(max_seconds, HARD_TIMEOUT_S)

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> "QueryCostConfig":
        if not d:
            return cls()
        return cls(
            max_rows=int(d.get("max_rows", DEFAULT_MAX_ROWS)),
            max_seconds=int(d.get("max_seconds", DEFAULT_MAX_SECONDS)),
        )

    def to_dict(self) -> dict[str, Any]:
        return {"max_rows": self.max_rows, "max_seconds": self.max_seconds}


class RateLimiter:
    """Thread-safe sliding-window rate limiter.

    Allows up to `max_calls` per `window_s` seconds. Call `acquire()` before
    the guarded operation; it returns (allowed, retry_in_seconds).
    """

    def __init__(self, max_calls: int, window_s: int = 60):
        self.max_calls = max_calls
        self.window_s = window_s
        self._calls: deque[float] = deque()
        self._lock = Lock()

    def acquire(self) -> tuple[bool, float]:
        """Returns (allowed, retry_in_seconds). If allowed, records the call."""
        now = time.monotonic()
        with self._lock:
            cutoff = now - self.window_s
            while self._calls and self._calls[0] < cutoff:
                self._calls.popleft()
            if len(self._calls) >= self.max_calls:
                retry_in = self._calls[0] + self.window_s - now
                return False, max(retry_in, 0.1)
            self._calls.append(now)
            return True, 0.0

    def peek(self) -> tuple[int, int]:
        """Returns (current_count, max_calls) without recording a call."""
        now = time.monotonic()
        with self._lock:
            cutoff = now - self.window_s
            while self._calls and self._calls[0] < cutoff:
                self._calls.popleft()
            return len(self._calls), self.max_calls


class RateLimitRegistry:
    """Manages rate limiters per connection (DB) and globally (LLM)."""

    def __init__(
        self,
        db_rpm: int = DEFAULT_DB_RPM,
        llm_rpm: int = DEFAULT_LLM_RPM,
    ):
        self._db_rpm = db_rpm
        self._llm_rpm = llm_rpm
        self._db_limiters: dict[str, RateLimiter] = {}
        self._llm_limiter = RateLimiter(llm_rpm, window_s=60)
        self._lock = Lock()

    def db_limiter(self, connection_name: str) -> RateLimiter:
        with self._lock:
            if connection_name not in self._db_limiters:
                self._db_limiters[connection_name] = RateLimiter(self._db_rpm, window_s=60)
            return self._db_limiters[connection_name]

    def check_db(self, connection_name: str) -> tuple[bool, float]:
        return self.db_limiter(connection_name).acquire()

    def check_llm(self) -> tuple[bool, float]:
        return self._llm_limiter.acquire()

    def set_db_rpm(self, rpm: int):
        with self._lock:
            self._db_rpm = rpm
            self._db_limiters.clear()

    def set_llm_rpm(self, rpm: int):
        self._llm_rpm = rpm
        self._llm_limiter = RateLimiter(rpm, window_s=60)
