"""Tests for query_desk.tools.limits — rate limiting and query cost caps."""

from __future__ import annotations

from freezegun import freeze_time

from query_desk.tools.limits import (
    DEFAULT_MAX_ROWS,
    DEFAULT_MAX_SECONDS,
    HARD_ROW_LIMIT,
    HARD_TIMEOUT_S,
    QueryCostConfig,
    RateLimiter,
    RateLimitRegistry,
)


class TestQueryCostConfig:
    def test_defaults(self):
        c = QueryCostConfig()
        assert c.max_rows == DEFAULT_MAX_ROWS
        assert c.max_seconds == DEFAULT_MAX_SECONDS

    def test_hard_row_limit_clamped(self):
        c = QueryCostConfig(max_rows=999_999_999)
        assert c.max_rows == HARD_ROW_LIMIT

    def test_hard_timeout_clamped(self):
        c = QueryCostConfig(max_seconds=999_999)
        assert c.max_seconds == HARD_TIMEOUT_S

    def test_from_dict_none(self):
        c = QueryCostConfig.from_dict(None)
        assert c.max_rows == DEFAULT_MAX_ROWS

    def test_from_dict_empty(self):
        c = QueryCostConfig.from_dict({})
        assert c.max_rows == DEFAULT_MAX_ROWS

    def test_from_dict_values(self):
        c = QueryCostConfig.from_dict({"max_rows": 100, "max_seconds": 10})
        assert c.max_rows == 100
        assert c.max_seconds == 10

    def test_to_dict_roundtrip(self):
        c = QueryCostConfig(max_rows=100, max_seconds=10)
        d = c.to_dict()
        assert d == {"max_rows": 100, "max_seconds": 10}


class TestRateLimiter:
    def test_under_limit_allows(self):
        rl = RateLimiter(max_calls=5, window_s=60)
        for _ in range(5):
            allowed, retry = rl.acquire()
            assert allowed is True
            assert retry == 0.0

    def test_at_limit_rejects(self):
        rl = RateLimiter(max_calls=3, window_s=60)
        for _ in range(3):
            rl.acquire()
        allowed, retry = rl.acquire()
        assert allowed is False
        assert retry > 0

    def test_window_expiry_resets(self):
        rl = RateLimiter(max_calls=2, window_s=10)
        with freeze_time("2024-01-01 00:00:00") as t:
            assert rl.acquire()[0]
            assert rl.acquire()[0]
            assert not rl.acquire()[0]
            # Advance past the window
            t.tick(delta=11)
            assert rl.acquire()[0]

    def test_peek_does_not_record(self):
        rl = RateLimiter(max_calls=3, window_s=60)
        rl.acquire()
        rl.acquire()
        count, max_c = rl.peek()
        assert count == 2
        assert max_c == 3
        # Peek didn't add to the count
        count2, _ = rl.peek()
        assert count2 == 2


class TestRateLimitRegistry:
    def test_db_limiter_lazy(self):
        reg = RateLimitRegistry()
        assert reg.db_limiter("foo").max_calls == 120  # DEFAULT_DB_RPM
        assert reg.db_limiter("bar") is reg.db_limiter("bar")

    def test_db_check_consumes(self):
        reg = RateLimitRegistry()
        # Two different connections get separate buckets
        a1, _ = reg.check_db("conn_a")
        b1, _ = reg.check_db("conn_b")
        a2, _ = reg.check_db("conn_a")
        assert a1 and b1 and a2

    def test_llm_check(self):
        reg = RateLimitRegistry()
        assert reg.check_llm()[0]

    def test_set_db_rpm_clears_buckets(self):
        reg = RateLimitRegistry(db_rpm=10)
        reg.check_db("conn_a")
        reg.set_db_rpm(100)
        # New bucket has more capacity
        for _ in range(20):
            assert reg.check_db("conn_a")[0]
