"""Market-data adapters: Alpha Vantage and Polygon. Both require the user's own API key; with no key
the provider reports NOT_CONFIGURED and nothing is invented."""
from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Protocol

from pydantic import BaseModel, ConfigDict

from finsight.agentic.pit import Bar
from finsight.agentic.providers.http import HttpTransport, ProviderError, RateLimiter, checked_get


class Quote(BaseModel):
    model_config = ConfigDict(frozen=True)
    symbol: str
    price: float
    as_of: datetime                 # the provider's own timestamp (never ours)
    resolution: str                 # "intraday" | "daily_close"
    previous_close: float | None = None
    volume: float | None = None
    currency: str = "USD"
    provider: str


class MarketDataProvider(Protocol):
    name: str
    def quote(self, symbol: str) -> Quote: ...
    def bars(self, symbol: str, start: date, end: date) -> list[Bar]: ...


def _f(value: object) -> float:
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError) as exc:
        raise ProviderError("BAD_RESPONSE", f"non-numeric value {value!r}") from exc


class AlphaVantageProvider:
    name = "alpha_vantage"
    URL = "https://www.alphavantage.co/query"

    def __init__(self, api_key: str | None, transport: HttpTransport, *, limiter: RateLimiter | None = None) -> None:
        self.api_key, self.transport, self.limiter = api_key, transport, limiter

    def _call(self, **params: str) -> dict:
        if not self.api_key:
            raise ProviderError("NOT_CONFIGURED", "ALPHAVANTAGE_API_KEY is not set", provider=self.name)
        resp = checked_get(self.transport, self.URL, provider=self.name, params={**params, "apikey": self.api_key}, limiter=self.limiter)
        data = resp.json()
        if not isinstance(data, dict):
            raise ProviderError("BAD_RESPONSE", "unexpected payload", provider=self.name)
        if "Error Message" in data:
            raise ProviderError("BAD_RESPONSE", str(data["Error Message"])[:200], provider=self.name)
        note = data.get("Note") or data.get("Information")
        if note:
            raise ProviderError("RATE_LIMIT", str(note)[:200], provider=self.name)
        return data

    def quote(self, symbol: str) -> Quote:
        data = self._call(function="GLOBAL_QUOTE", symbol=symbol)
        q = data.get("Global Quote") or {}
        if not q.get("05. price"):
            raise ProviderError("BAD_RESPONSE", f"no quote for {symbol}", provider=self.name)
        day = datetime.strptime(q["07. latest trading day"], "%Y-%m-%d").replace(tzinfo=UTC, hour=21)  # session close, UTC approx
        return Quote(symbol=symbol.upper(), price=_f(q["05. price"]), as_of=day, resolution="daily_close",
                     previous_close=_f(q["08. previous close"]) if q.get("08. previous close") else None,
                     volume=_f(q["06. volume"]) if q.get("06. volume") else None, provider=self.name)

    def bars(self, symbol: str, start: date, end: date) -> list[Bar]:
        data = self._call(function="TIME_SERIES_DAILY", symbol=symbol, outputsize="full")
        series = data.get("Time Series (Daily)")
        if not isinstance(series, dict):
            raise ProviderError("BAD_RESPONSE", f"no daily series for {symbol}", provider=self.name)
        out = []
        for day, row in series.items():
            d = datetime.strptime(day, "%Y-%m-%d").date()
            if start <= d <= end:
                out.append(Bar(timestamp=datetime(d.year, d.month, d.day, tzinfo=UTC), open=_f(row["1. open"]), high=_f(row["2. high"]),
                               low=_f(row["3. low"]), close=_f(row["4. close"]), volume=_f(row.get("5. volume", 0))))
        return sorted(out, key=lambda b: b.timestamp)


class PolygonProvider:
    name = "polygon"
    BASE = "https://api.polygon.io"

    def __init__(self, api_key: str | None, transport: HttpTransport, *, limiter: RateLimiter | None = None) -> None:
        self.api_key, self.transport, self.limiter = api_key, transport, limiter

    def _call(self, path: str, **params: str) -> dict:
        if not self.api_key:
            raise ProviderError("NOT_CONFIGURED", "POLYGON_API_KEY is not set", provider=self.name)
        resp = checked_get(self.transport, f"{self.BASE}{path}", provider=self.name, params={**params, "apiKey": self.api_key}, limiter=self.limiter)
        data = resp.json()
        if not isinstance(data, dict) or data.get("status") not in ("OK", "DELAYED"):
            raise ProviderError("BAD_RESPONSE", str((data or {}).get("error") or "unexpected payload")[:200], provider=self.name)
        return data

    def quote(self, symbol: str) -> Quote:
        data = self._call(f"/v2/aggs/ticker/{symbol.upper()}/prev", adjusted="true")
        rows = data.get("results") or []
        if not rows:
            raise ProviderError("BAD_RESPONSE", f"no quote for {symbol}", provider=self.name)
        r = rows[0]
        return Quote(symbol=symbol.upper(), price=_f(r["c"]), as_of=datetime.fromtimestamp(r["t"] / 1000, tz=UTC), resolution="daily_close",
                     volume=_f(r["v"]) if "v" in r else None, provider=self.name)

    def bars(self, symbol: str, start: date, end: date) -> list[Bar]:
        data = self._call(f"/v2/aggs/ticker/{symbol.upper()}/range/1/day/{start.isoformat()}/{end.isoformat()}", adjusted="true", sort="asc", limit="5000")
        return [Bar(timestamp=datetime.fromtimestamp(r["t"] / 1000, tz=UTC), open=_f(r["o"]), high=_f(r["h"]), low=_f(r["l"]),
                    close=_f(r["c"]), volume=_f(r.get("v", 0))) for r in data.get("results") or []]


class FallbackMarketData:
    """Tries providers in order. If every provider fails, the failure is raised: there is no synthetic fallback."""
    name = "fallback"

    def __init__(self, providers: Sequence[MarketDataProvider]) -> None:
        self.providers = list(providers)
        self.last_provider = self.name

    def _try(self, fn: str, *args):
        errors = []
        for p in self.providers:
            try:
                result = getattr(p, fn)(*args)
                self.last_provider = p.name
                return result
            except ProviderError as exc:
                errors.append(f"{p.name}: {exc.code}")
        raise ProviderError("UNAVAILABLE", "all market-data providers failed (" + "; ".join(errors) + ")" if errors else "no market-data provider configured")

    def quote(self, symbol: str) -> Quote:
        return self._try("quote", symbol)

    def bars(self, symbol: str, start: date, end: date) -> list[Bar]:
        return self._try("bars", symbol, start, end)


def default_window(end: date, days: int = 365) -> tuple[date, date]:
    return end - timedelta(days=days), end
