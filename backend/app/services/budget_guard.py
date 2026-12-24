from __future__ import annotations

import os
import threading
from collections.abc import Callable
from datetime import datetime
from zoneinfo import ZoneInfo

DEFAULT_GCP_DAILY_CALL_LIMIT = 60
DEFAULT_MAX_AUDIO_BYTES = 512_000
BUDGET_TIMEZONE_NAME = "Asia/Shanghai"
BUDGET_TIMEZONE = ZoneInfo(BUDGET_TIMEZONE_NAME)


def _parse_non_negative_int_env(env_name: str, default: int) -> int:
    raw = os.getenv(env_name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw.strip())
    except ValueError:
        return default
    return max(0, value)


class GCPBudgetGuard:
    """In-memory daily budget guardrail for live GCP Vertex AI / Gemini calls.

    Protects against runaway cloud bills by enforcing:
    1. Daily cloud call cap (`SPROUT_GCP_DAILY_CALL_LIMIT`, default 60/day in Asia/Shanghai).
    2. Per-request raw audio size cap (`SPROUT_MAX_AUDIO_BYTES`, default 512,000 bytes).

    When either guardrail trips, callers gracefully degrade to the zero-cost local
    heuristic assessor or curriculum dialogue engine without throwing errors to the child.
    """

    def __init__(
        self,
        daily_call_limit: int | None = None,
        max_audio_bytes: int | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.daily_call_limit = (
            _parse_non_negative_int_env("SPROUT_GCP_DAILY_CALL_LIMIT", DEFAULT_GCP_DAILY_CALL_LIMIT)
            if daily_call_limit is None
            else max(0, int(daily_call_limit))
        )
        self.max_audio_bytes = (
            _parse_non_negative_int_env("SPROUT_MAX_AUDIO_BYTES", DEFAULT_MAX_AUDIO_BYTES)
            if max_audio_bytes is None
            else max(0, int(max_audio_bytes))
        )
        self._clock: Callable[[], datetime] = clock or (lambda: datetime.now(BUDGET_TIMEZONE))
        self._lock = threading.Lock()
        self._current_date: str = self._today_str()
        self._calls_used_today: int = 0

    @classmethod
    def from_env(cls, clock: Callable[[], datetime] | None = None) -> GCPBudgetGuard:
        return cls(clock=clock)

    def _today_str(self) -> str:
        now = self._clock()
        if now.tzinfo is None:
            localized = now.replace(tzinfo=BUDGET_TIMEZONE)
        else:
            localized = now.astimezone(BUDGET_TIMEZONE)
        return localized.strftime("%Y-%m-%d")

    def _rollover_if_needed_locked(self) -> str:
        today = self._today_str()
        if today != self._current_date:
            self._current_date = today
            self._calls_used_today = 0
        return today

    def is_audio_within_limit(self, audio_byte_length: int) -> bool:
        """Check whether decoded audio bytes fit within the per-request audio cap."""
        return 0 <= audio_byte_length <= self.max_audio_bytes

    def try_consume_call(self) -> bool:
        """Atomically check and consume 1 daily cloud call slot; returns False if exhausted."""
        with self._lock:
            self._rollover_if_needed_locked()
            if self._calls_used_today >= self.daily_call_limit:
                return False
            self._calls_used_today += 1
            return True

    def remaining_calls(self) -> int:
        with self._lock:
            self._rollover_if_needed_locked()
            return max(0, self.daily_call_limit - self._calls_used_today)

    def snapshot(self) -> dict[str, int | str]:
        """Return safe, secret-free daily quota telemetry for `/health` and parent dashboards."""
        with self._lock:
            today = self._rollover_if_needed_locked()
            used = self._calls_used_today
            remaining = max(0, self.daily_call_limit - used)
            return {
                "timezone": BUDGET_TIMEZONE_NAME,
                "date": today,
                "daily_call_limit": self.daily_call_limit,
                "calls_used_today": used,
                "calls_remaining_today": remaining,
                "max_audio_bytes": self.max_audio_bytes,
            }
