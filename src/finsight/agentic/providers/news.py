"""News adapters: Alpha Vantage NEWS_SENTIMENT (key) and GDELT (keyless). Only metadata, titles and
provider summaries are stored; full article text is fetched only where robots.txt allows."""
from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Protocol

from pydantic import BaseModel, ConfigDict

from finsight.agentic.providers.http import HttpTransport, ProviderError, RateLimiter, RobotsGuard, checked_get


class NewsItem(BaseModel):
    model_config = ConfigDict(frozen=True)
    title: str
    url: str
    source: str
    published_at: datetime
    summary: str = ""
    provider: str
    sentiment: float | None = None      # provider-supplied; labelled as such, never our own claim


class NewsProvider(Protocol):
    name: str
    def search(self, query: str, *, limit: int = 20) -> list[NewsItem]: ...


def _ts(raw: str) -> datetime:
    for fmt in ("%Y%m%dT%H%M%S", "%Y%m%dT%H%M%SZ"):
        try:
            return datetime.strptime(raw, fmt).replace(tzinfo=UTC)
        except ValueError:
            continue
    raise ProviderError("BAD_RESPONSE", f"unrecognised timestamp {raw!r}")


class AlphaVantageNews:
    name = "alpha_vantage_news"

    def __init__(self, api_key: str | None, transport: HttpTransport, *, limiter: RateLimiter | None = None) -> None:
        self.api_key, self.transport, self.limiter = api_key, transport, limiter

    def search(self, query: str, *, limit: int = 20) -> list[NewsItem]:
        if not self.api_key:
            raise ProviderError("NOT_CONFIGURED", "ALPHAVANTAGE_API_KEY is not set", provider=self.name)
        data = checked_get(self.transport, "https://www.alphavantage.co/query", provider=self.name, limiter=self.limiter,
                           params={"function": "NEWS_SENTIMENT", "tickers": query.upper(), "limit": str(limit), "apikey": self.api_key}).json()
        if not isinstance(data, dict):
            raise ProviderError("BAD_RESPONSE", "unexpected payload", provider=self.name)
        note = data.get("Note") or data.get("Information")
        if note:
            raise ProviderError("RATE_LIMIT", str(note)[:200], provider=self.name)
        items = []
        for row in data.get("feed") or []:
            try:
                items.append(NewsItem(title=row["title"], url=row["url"], source=row.get("source", ""), published_at=_ts(row["time_published"]),
                                      summary=row.get("summary", ""), provider=self.name,
                                      sentiment=float(row["overall_sentiment_score"]) if "overall_sentiment_score" in row else None))
            except (KeyError, ValueError):
                continue
        return items[:limit]


class GdeltNews:
    name = "gdelt"

    def __init__(self, transport: HttpTransport, *, limiter: RateLimiter | None = None) -> None:
        self.transport, self.limiter = transport, limiter

    def search(self, query: str, *, limit: int = 20) -> list[NewsItem]:
        resp = checked_get(self.transport, "https://api.gdeltproject.org/api/v2/doc/doc", provider=self.name, limiter=self.limiter,
                           params={"query": query, "mode": "artlist", "format": "json", "maxrecords": str(limit), "sort": "datedesc"})
        try:
            data = resp.json()
        except ProviderError:
            return []                       # GDELT answers plain text when nothing matches
        items = []
        for row in (data or {}).get("articles", []) if isinstance(data, dict) else []:
            try:
                items.append(NewsItem(title=row["title"], url=row["url"], source=row.get("domain", ""), published_at=_ts(row["seendate"]), provider=self.name))
            except (KeyError, ProviderError):
                continue
        return items[:limit]


_TAGS = re.compile(r"<(script|style)[^>]*>.*?</\1>|<[^>]+>", re.S | re.I)


def strip_html(html: str) -> str:
    return re.sub(r"\s+", " ", _TAGS.sub(" ", html)).strip()


def fetch_public_article(url: str, transport: HttpTransport, robots: RobotsGuard, user_agent: str) -> str:
    """Fetch a public page only if robots.txt allows; paywalls/logins are reported, never bypassed."""
    if not robots.allowed(url):
        raise ProviderError("FORBIDDEN", "robots.txt disallows fetching this page", provider="article")
    resp = transport.get(url, headers={"User-Agent": user_agent})
    if resp.status in (401, 402, 403):
        raise ProviderError("FORBIDDEN", f"page requires access (HTTP {resp.status}); not bypassed", provider="article")
    if resp.status != 200:
        raise ProviderError("UNAVAILABLE", f"HTTP {resp.status}", provider="article")
    return strip_html(resp.body)[:60_000]


def detect_duplicates(items: list[NewsItem]) -> list[NewsItem]:
    seen, out = set(), []
    for it in items:
        key = re.sub(r"\W+", "", it.title.lower())[:80]
        if key not in seen:
            seen.add(key)
            out.append(it)
    return out


class FallbackNews:
    name = "fallback_news"

    def __init__(self, providers: list[NewsProvider]) -> None:
        self.providers = providers

    def search(self, query: str, *, limit: int = 20) -> list[NewsItem]:
        errors = []
        for p in self.providers:
            try:
                return detect_duplicates(p.search(query, limit=limit))
            except ProviderError as exc:
                errors.append(f"{p.name}: {exc.code}")
        raise ProviderError("UNAVAILABLE", "all news providers failed (" + "; ".join(errors) + ")")
