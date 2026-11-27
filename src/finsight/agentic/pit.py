"""Point-in-time data contract (Part 27): every observation records when it happened, when it was
published and when we could first have known it. ``as_of`` queries never return later knowledge."""
from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime, timedelta
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, model_validator


def utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class Observation(BaseModel):
    """One fact about one subject. ``first_available_at`` is when this system could first have seen it."""
    model_config = ConfigDict(frozen=True)
    subject: str                                    # e.g. "AAPL", "FRED:CPIAUCSL"
    field: str                                      # e.g. "close", "value", "headline"
    value: float | str | None
    event_time: datetime                            # when the thing happened / period it describes
    source_published_at: datetime | None = None     # when the source says it published it
    first_available_at: datetime                    # when we first had it (ingestion time or vintage date)
    vintage: str | None = None                      # ALFRED realtime_start when applicable
    source: str
    source_url: str | None = None
    provider_timestamp: datetime | None = None
    currency: str | None = None
    adjusted: bool = False
    revision_of: str | None = None
    content_hash: str = ""

    @model_validator(mode="after")
    def _normalise(self) -> "Observation":
        for name in ("event_time", "source_published_at", "first_available_at", "provider_timestamp"):
            v = getattr(self, name)
            if v is not None and v.tzinfo is None:
                object.__setattr__(self, name, v.replace(tzinfo=UTC))
        if not self.content_hash:
            blob = json.dumps([self.subject, self.field, self.value, self.event_time.isoformat(), self.vintage, self.source], default=str)
            object.__setattr__(self, "content_hash", hashlib.sha256(blob.encode()).hexdigest())
        return self


def as_of(observations: Iterable[Observation], cutoff: datetime, *, subject: str | None = None,
          field: str | None = None) -> list[Observation]:
    """Return, per (subject, field, event_time), the latest revision known at ``cutoff``.
    Anything first available after the cutoff is invisible, even if its event_time is earlier."""
    cutoff = utc(cutoff)
    best: dict[tuple[str, str, datetime], Observation] = {}
    for obs in observations:
        if subject and obs.subject != subject:
            continue
        if field and obs.field != field:
            continue
        if obs.first_available_at > cutoff or obs.event_time > cutoff:
            continue
        key = (obs.subject, obs.field, obs.event_time)
        cur = best.get(key)
        if cur is None or obs.first_available_at >= cur.first_available_at:
            best[key] = obs
    return sorted(best.values(), key=lambda o: (o.subject, o.field, o.event_time))


class Severity(StrEnum):
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"


class QualityIssue(BaseModel):
    code: str
    severity: Severity
    message: str
    subject: str | None = None


class Bar(BaseModel):
    model_config = ConfigDict(frozen=True)
    timestamp: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float | None = None


def check_bars(symbol: str, bars: Sequence[Bar], *, max_daily_move: float = 0.5, max_gap_days: int = 6) -> list[QualityIssue]:
    """Deterministic data-quality checks on price bars."""
    issues: list[QualityIssue] = []
    if not bars:
        return [QualityIssue(code="EMPTY", severity=Severity.ERROR, message="no bars returned", subject=symbol)]
    seen: set[datetime] = set()
    prev: Bar | None = None
    for bar in bars:
        if bar.timestamp in seen:
            issues.append(QualityIssue(code="DUPLICATE_TIMESTAMP", severity=Severity.ERROR, message=f"duplicate bar {bar.timestamp:%Y-%m-%d}", subject=symbol))
        seen.add(bar.timestamp)
        values = (bar.open, bar.high, bar.low, bar.close)
        if any(not math.isfinite(v) or v <= 0 for v in values):
            issues.append(QualityIssue(code="NON_POSITIVE_PRICE", severity=Severity.ERROR, message=f"invalid price at {bar.timestamp:%Y-%m-%d}", subject=symbol))
            prev = bar
            continue
        if bar.high < max(bar.open, bar.close, bar.low) or bar.low > min(bar.open, bar.close, bar.high):
            issues.append(QualityIssue(code="OHLC_INCONSISTENT", severity=Severity.ERROR, message=f"high/low inconsistent at {bar.timestamp:%Y-%m-%d}", subject=symbol))
        if bar.volume is not None and bar.volume < 0:
            issues.append(QualityIssue(code="NEGATIVE_VOLUME", severity=Severity.ERROR, message=f"negative volume at {bar.timestamp:%Y-%m-%d}", subject=symbol))
        if prev is not None:
            if bar.timestamp < prev.timestamp:
                issues.append(QualityIssue(code="OUT_OF_ORDER", severity=Severity.WARNING, message="bars are not in ascending time order", subject=symbol))
            elif bar.timestamp - prev.timestamp > timedelta(days=max_gap_days):
                issues.append(QualityIssue(code="GAP", severity=Severity.WARNING, message=f"gap of {(bar.timestamp - prev.timestamp).days} days before {bar.timestamp:%Y-%m-%d}", subject=symbol))
            if prev.close > 0 and abs(bar.close / prev.close - 1) > max_daily_move:
                issues.append(QualityIssue(code="EXTREME_MOVE", severity=Severity.WARNING, message=f"{bar.close / prev.close - 1:+.0%} move at {bar.timestamp:%Y-%m-%d} (possible split or bad tick)", subject=symbol))
        prev = bar
    return issues


def quote_freshness(quote_time: datetime, now: datetime, *, max_age: timedelta = timedelta(minutes=20),
                    market_open: bool = True) -> QualityIssue | None:
    """A quote is only usable for paper pricing when it is fresh while the market is open."""
    age = utc(now) - utc(quote_time)
    if age < timedelta(0):
        return QualityIssue(code="FUTURE_QUOTE", severity=Severity.ERROR, message="quote timestamp is in the future")
    if market_open and age > max_age:
        return QualityIssue(code="STALE_QUOTE", severity=Severity.ERROR, message=f"quote is {int(age.total_seconds() // 60)} minutes old")
    if not market_open and age > timedelta(days=5):
        return QualityIssue(code="STALE_QUOTE", severity=Severity.WARNING, message=f"last close is {age.days} days old")
    return None


def has_errors(issues: Iterable[QualityIssue]) -> bool:
    return any(i.severity is Severity.ERROR for i in issues)
