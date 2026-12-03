"""LLM cost metering, budget alerts and the hard stop on bulk jobs (USD)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime

from app.core.errors import AppError, ErrorCode
from app.store.tables import Table


@dataclass(frozen=True)
class Price:
    model: str
    input_per_m: float = 0.0
    cached_per_m: float = 0.0
    output_per_m: float = 0.0
    per_minute: float | None = None
    effective_from: date = date(2026, 1, 1)


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    cached_tokens: int = 0
    output_tokens: int = 0
    audio_minutes: float = 0.0


class PriceBook:
    """Admin-maintained prices. The price in force on the call date is used, so history stays correct."""

    def __init__(self, prices: list[Price]) -> None:
        self._prices = sorted(prices, key=lambda p: p.effective_from)

    def price_for(self, model: str, on: date) -> Price:
        matches = [p for p in self._prices if p.model == model and p.effective_from <= on]
        if not matches:
            raise AppError(ErrorCode.INTERNAL_ERROR, f"No price configured for model {model}")
        return matches[-1]


def cost_usd(usage: Usage, price: Price) -> float:
    if price.per_minute is not None:
        return round(usage.audio_minutes * price.per_minute, 6)
    billable_input = max(usage.input_tokens - usage.cached_tokens, 0)
    cost = (
        billable_input * price.input_per_m + usage.cached_tokens * price.cached_per_m + usage.output_tokens * price.output_per_m
    ) / 1_000_000
    return round(cost, 6)


class Budget:
    def __init__(
        self,
        usage_log: Table,
        monthly_budget_usd: float,
        hard_stop: bool = True,
        notify: Callable[[str, float], None] = lambda level, pct: None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.usage_log = usage_log
        self.monthly_budget_usd = monthly_budget_usd
        self.hard_stop = hard_stop
        self.notify = notify
        self.clock = clock
        self._alerted: set[str] = set()  # also de-duplicated across processes by the notifier

    def month_to_date(self) -> float:
        month = self.clock().strftime("%Y-%m")
        return round(sum(float(r.get("cost_usd") or 0) for r in self.usage_log.find(lambda r: str(r["timestamp_utc"]).startswith(month))), 6)

    def check_bulk_job(self, estimated_usd: float, queued_usd: float = 0.0, approved: bool = False) -> float:
        """Return projected spend as a fraction of budget; raise if the hard stop applies."""
        projected = (self.month_to_date() + queued_usd + estimated_usd) / max(self.monthly_budget_usd, 0.01)
        if projected > 1 and self.hard_stop and not approved:
            raise AppError(
                ErrorCode.BUDGET_HARD_STOP,
                "This job would exceed the monthly AI budget. Administrator approval is required.",
                {"projected_pct": round(projected * 100, 1), "estimated_usd": round(estimated_usd, 2)},
            )
        return projected

    def after_spend(self) -> None:
        """Send each threshold alert once per month."""
        pct = self.month_to_date() / max(self.monthly_budget_usd, 0.01)
        month = self.clock().strftime("%Y-%m")
        for level, threshold in (("80", 0.8), ("100", 1.0)):
            key = f"{month}:{level}"
            if pct >= threshold and key not in self._alerted:
                self._alerted.add(key)
                self.notify(level, pct)
