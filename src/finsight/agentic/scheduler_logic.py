"""Logic for scheduled and monitoring jobs (Part 31/32).

The scheduler is *structurally* unable to create financial transactions: the ports below contain no order
function. Marking positions to market updates a display price only, and only from a validated quote.
"""
from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any, Protocol

from finsight.agentic import analytics as an
from finsight.agentic.pit import quote_freshness
from finsight.agentic.providers.http import ProviderError
from finsight.agentic.providers.market import Quote


class ScheduleKind(StrEnum):
    REFRESH_QUOTES = "REFRESH_QUOTES"
    MARK_TO_MARKET = "MARK_TO_MARKET"
    MONITORING_CHECK = "MONITORING_CHECK"
    SCHEDULED_RESEARCH = "SCHEDULED_RESEARCH"
    OUTCOME_EVALUATION = "OUTCOME_EVALUATION"
    DRIFT_CHECK = "DRIFT_CHECK"
    EVALUATION_SUITE = "EVALUATION_SUITE"


MIN_INTERVAL_MINUTES = 5


class QuoteSource(Protocol):
    def quote(self, symbol: str) -> Quote: ...


@dataclass
class ValidatedQuote:
    symbol: str
    quote: Quote | None
    usable: bool
    issue: str | None = None


def validated_quote(source: QuoteSource, symbol: str, now: datetime, *, max_age_minutes: int = 20) -> ValidatedQuote:
    """Fetch and validate. A failure or stale quote is returned as unusable: no substitute price is ever produced."""
    try:
        q = source.quote(symbol)
    except ProviderError as exc:
        return ValidatedQuote(symbol, None, False, f"{exc.code}: {exc}")
    if q.price <= 0:
        return ValidatedQuote(symbol, q, False, "non-positive price")
    status = an.market_status(now)
    issue = quote_freshness(q.as_of, now, max_age=timedelta(minutes=max_age_minutes), market_open=status["is_open"])
    if q.resolution == "daily_close" and status["is_open"]:
        issue = issue or None                              # daily-close quotes during the session are labelled, not hidden
    return ValidatedQuote(symbol, q, issue is None or issue.severity.value != "ERROR", issue.message if issue else None)


def mark_to_market(positions: Sequence[dict], cash: float, quotes: dict[str, ValidatedQuote], now: datetime) -> dict:
    """positions: [{symbol, quantity, average_entry_price}]. Positions without a usable quote are SKIPPED and reported."""
    marked, skipped, mv = [], [], 0.0
    for p in positions:
        vq = quotes.get(p["symbol"])
        if vq is None or not vq.usable or vq.quote is None:
            skipped.append({"symbol": p["symbol"], "reason": (vq.issue if vq else "no quote requested") or "quote unusable"})
            continue
        value = float(p["quantity"]) * vq.quote.price
        mv += value
        marked.append({"symbol": p["symbol"], "quantity": float(p["quantity"]), "mark_price": vq.quote.price, "quote_as_of": vq.quote.as_of.isoformat(),
                       "provider": vq.quote.provider, "market_value": value, "unrealised_pnl": (vq.quote.price - float(p["average_entry_price"])) * float(p["quantity"])})
    complete = not skipped
    return {"as_of": now.isoformat(), "market_value": mv, "cash": cash, "equity": mv + cash if complete else None, "positions": marked, "skipped": skipped,
            "complete": complete, "note": None if complete else "equity not reported: some positions had no validated quote"}


# ---------------------------------------------------------------- monitoring
@dataclass
class Alert:
    kind: str
    severity: str
    message: str
    dedupe_key: str
    payload: dict[str, Any] = field(default_factory=dict)


class MonitoringPorts(Protocol):
    def quote(self, symbol: str) -> Quote: ...
    def filings_since(self, symbol: str, since: datetime) -> list[dict]: ...
    def news_since(self, symbol: str, since: datetime) -> list[dict]: ...
    def upcoming_earnings(self, symbol: str, within_days: int) -> list[dict]: ...


IMPORTANT_EVENTS = {"LEGAL_REGULATORY", "EARNINGS", "GUIDANCE", "M_AND_A", "MANAGEMENT"}


def check_subscription(symbol: str, monitors: Sequence[str], since: datetime, ports: MonitoringPorts, now: datetime, *, report_age_days: int | None = None,
                       price_move_threshold: float = 0.05) -> tuple[list[Alert], list[str]]:
    """Returns (alerts, notes). A failing data source adds a note instead of silently passing."""
    alerts: list[Alert] = []
    notes: list[str] = []

    def guard(name: str, fn: Callable[[], None]) -> None:
        if name not in monitors:
            return
        try:
            fn()
        except ProviderError as exc:
            notes.append(f"{name}: {exc.code}")

    def price() -> None:
        q = ports.quote(symbol)
        if q.previous_close:
            move = q.price / q.previous_close - 1
            if abs(move) >= price_move_threshold:
                alerts.append(Alert("PRICE_MOVE", "WARNING", f"{symbol} moved {move:+.1%} versus the previous close ({q.provider}, {q.as_of:%Y-%m-%d})",
                                    f"price:{symbol}:{q.as_of:%Y-%m-%d}", {"move": move, "price": q.price}))

    def filings() -> None:
        for f in ports.filings_since(symbol, since):
            alerts.append(Alert("NEW_FILING", "INFO", f"{symbol} filed {f['form']} on {f['filing_date'][:10]}", f"filing:{f['accession']}", f))

    def news() -> None:
        for n in ports.news_since(symbol, since):
            labels = set(an.classify_event(n["title"])["labels"]) & IMPORTANT_EVENTS
            if labels:
                alerts.append(Alert("NEWS_EVENT", "INFO", f"{symbol}: {n['title'][:140]} ({', '.join(sorted(labels))})", f"news:{n['url']}", {**n, "labels": sorted(labels)}))

    def earnings() -> None:
        for e in ports.upcoming_earnings(symbol, 7):
            alerts.append(Alert("EARNINGS_UPCOMING", "INFO", f"{symbol} reports earnings on {e['report_date']}", f"earnings:{symbol}:{e['report_date']}", e))

    guard("price_and_volatility", price)
    guard("sec_filings", filings)
    guard("news", news)
    guard("earnings_calendar", earnings)
    if "evidence_staleness" in monitors and report_age_days is not None and report_age_days > 30:
        alerts.append(Alert("STALE_RESEARCH", "INFO", f"Research on {symbol} is {report_age_days} days old; consider refreshing", f"stale:{symbol}:{now:%Y-%m}", {"age_days": report_age_days}))
    return alerts, notes


# ---------------------------------------------------------------- job guard
def validate_schedule(kind: str, interval_minutes: int, config: dict, *, autonomy_level: int) -> list[str]:
    problems = []
    if kind not in {k.value for k in ScheduleKind}:
        problems.append(f"unknown schedule kind {kind!r}")
    if interval_minutes < MIN_INTERVAL_MINUTES:
        problems.append(f"interval must be at least {MIN_INTERVAL_MINUTES} minutes")
    if autonomy_level < 2:
        problems.append("scheduled jobs need autonomy level 2 or higher (current level is 1: assisted research only)")
    forbidden = {"order", "orders", "place_order", "submit_order", "trade", "transaction"}
    if forbidden & {str(k).lower() for k in config}:
        problems.append("schedules cannot carry order or transaction instructions")
    return problems


def is_due(last_run_at: datetime | None, interval_minutes: int, now: datetime) -> bool:
    return last_run_at is None or (now.astimezone(UTC) - last_run_at.astimezone(UTC)) >= timedelta(minutes=interval_minutes)
