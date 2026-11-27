"""Earnings calendar/history (Alpha Vantage) and corporate actions (Polygon)."""
from __future__ import annotations

import csv
import io
from datetime import UTC, date, datetime

from pydantic import BaseModel, ConfigDict

from finsight.agentic.providers.http import HttpTransport, ProviderError, RateLimiter, checked_get


class EarningsEvent(BaseModel):
    model_config = ConfigDict(frozen=True)
    symbol: str
    report_date: date
    fiscal_period_end: date | None = None
    eps_estimate: float | None = None
    eps_actual: float | None = None
    provider: str


def _opt(v: object) -> float | None:
    try:
        return float(v) if v not in (None, "", "None") else None  # type: ignore[arg-type]
    except ValueError:
        return None


def _day(v: str | None) -> date | None:
    return date.fromisoformat(v) if v else None


class AlphaVantageEarnings:
    name = "alpha_vantage_earnings"
    URL = "https://www.alphavantage.co/query"

    def __init__(self, api_key: str | None, transport: HttpTransport, *, limiter: RateLimiter | None = None) -> None:
        self.api_key, self.transport, self.limiter = api_key, transport, limiter

    def _need_key(self) -> str:
        if not self.api_key:
            raise ProviderError("NOT_CONFIGURED", "ALPHAVANTAGE_API_KEY is not set", provider=self.name)
        return self.api_key

    def calendar(self, symbol: str, horizon: str = "3month") -> list[EarningsEvent]:
        resp = checked_get(self.transport, self.URL, provider=self.name, limiter=self.limiter,
                           params={"function": "EARNINGS_CALENDAR", "symbol": symbol.upper(), "horizon": horizon, "apikey": self._need_key()})
        if resp.body.lstrip().startswith("{"):
            raise ProviderError("RATE_LIMIT", resp.body[:200], provider=self.name)
        out = []
        for row in csv.DictReader(io.StringIO(resp.body)):
            if not row.get("reportDate"):
                continue
            out.append(EarningsEvent(symbol=symbol.upper(), report_date=date.fromisoformat(row["reportDate"]), fiscal_period_end=_day(row.get("fiscalDateEnding")),
                                     eps_estimate=_opt(row.get("estimate")), provider=self.name))
        return out

    def history(self, symbol: str) -> list[EarningsEvent]:
        data = checked_get(self.transport, self.URL, provider=self.name, limiter=self.limiter,
                           params={"function": "EARNINGS", "symbol": symbol.upper(), "apikey": self._need_key()}).json()
        if not isinstance(data, dict) or "quarterlyEarnings" not in data:
            raise ProviderError("RATE_LIMIT" if isinstance(data, dict) and (data.get("Note") or data.get("Information")) else "BAD_RESPONSE",
                                "no earnings history in response", provider=self.name)
        return [EarningsEvent(symbol=symbol.upper(), report_date=date.fromisoformat(r["reportedDate"]), fiscal_period_end=_day(r.get("fiscalDateEnding")),
                              eps_estimate=_opt(r.get("estimatedEPS")), eps_actual=_opt(r.get("reportedEPS")), provider=self.name)
                for r in data["quarterlyEarnings"] if r.get("reportedDate")]


class PolygonCorporateActions:
    name = "polygon_actions"
    BASE = "https://api.polygon.io"

    def __init__(self, api_key: str | None, transport: HttpTransport, *, limiter: RateLimiter | None = None) -> None:
        self.api_key, self.transport, self.limiter = api_key, transport, limiter

    def _get(self, path: str, **params: str) -> list[dict]:
        if not self.api_key:
            raise ProviderError("NOT_CONFIGURED", "POLYGON_API_KEY is not set", provider=self.name)
        data = checked_get(self.transport, f"{self.BASE}{path}", provider=self.name, limiter=self.limiter, params={**params, "apiKey": self.api_key}).json()
        if not isinstance(data, dict) or data.get("status") != "OK":
            raise ProviderError("BAD_RESPONSE", "unexpected payload", provider=self.name)
        return list(data.get("results") or [])

    def dividends(self, symbol: str) -> list[dict]:
        return [{"ex_date": r.get("ex_dividend_date"), "pay_date": r.get("pay_date"), "cash_amount": r.get("cash_amount"), "currency": r.get("currency", "USD")}
                for r in self._get("/v3/reference/dividends", ticker=symbol.upper(), limit="20", order="desc")]

    def splits(self, symbol: str) -> list[dict]:
        return [{"execution_date": r.get("execution_date"), "split_from": r.get("split_from"), "split_to": r.get("split_to")}
                for r in self._get("/v3/reference/splits", ticker=symbol.upper(), limit="20", order="desc")]


def now_utc() -> datetime:
    return datetime.now(UTC)
