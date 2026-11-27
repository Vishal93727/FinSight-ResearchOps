"""Minimal HTTP layer (standard library only) with rate limiting, retries and a robots/licence guard."""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Protocol


class ProviderError(Exception):
    """Provider call failed. ``code`` is stable for the UI: UNAVAILABLE, AUTH, RATE_LIMIT, BAD_RESPONSE, NOT_CONFIGURED, FORBIDDEN."""
    def __init__(self, code: str, message: str, *, provider: str = "") -> None:
        super().__init__(message)
        self.code, self.provider = code, provider


@dataclass(frozen=True)
class HttpResponse:
    status: int
    body: str
    headers: Mapping[str, str]

    def json(self) -> object:
        try:
            return json.loads(self.body)
        except json.JSONDecodeError as exc:
            raise ProviderError("BAD_RESPONSE", "response was not valid JSON") from exc


class HttpTransport(Protocol):
    def get(self, url: str, *, params: Mapping[str, str] | None = None, headers: Mapping[str, str] | None = None,
            timeout: float = 20.0) -> HttpResponse: ...


class UrllibTransport:
    def get(self, url: str, *, params: Mapping[str, str] | None = None, headers: Mapping[str, str] | None = None,
            timeout: float = 20.0) -> HttpResponse:
        if params:
            url = f"{url}{'&' if '?' in url else '?'}{urllib.parse.urlencode(params)}"
        req = urllib.request.Request(url, headers=dict(headers or {}))
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - https URLs built by adapters
                return HttpResponse(resp.status, resp.read().decode("utf-8", "replace"), dict(resp.headers))
        except urllib.error.HTTPError as exc:
            return HttpResponse(exc.code, exc.read().decode("utf-8", "replace") if exc.fp else "", dict(exc.headers or {}))
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise ProviderError("UNAVAILABLE", f"network error: {type(exc).__name__}") from exc


class RateLimiter:
    def __init__(self, per_second: float, *, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self.interval, self.clock, self.sleep, self._last = 1.0 / per_second, clock, sleep, None

    def wait(self) -> None:
        now = self.clock()
        if self._last is not None and now - self._last < self.interval:
            self.sleep(self.interval - (now - self._last))
            now = self.clock()
        self._last = now


def checked_get(transport: HttpTransport, url: str, *, provider: str, params: Mapping[str, str] | None = None,
                headers: Mapping[str, str] | None = None, limiter: RateLimiter | None = None, retries: int = 2,
                sleep: Callable[[float], None] = time.sleep) -> HttpResponse:
    """GET with rate limit, bounded retry on 429/5xx, and status mapping to ``ProviderError``."""
    last: ProviderError | None = None
    for attempt in range(retries + 1):
        if limiter:
            limiter.wait()
        try:
            resp = transport.get(url, params=params, headers=headers)
        except ProviderError as exc:
            last = ProviderError(exc.code, str(exc), provider=provider)
        else:
            if resp.status == 200:
                return resp
            if resp.status in (401, 403):
                raise ProviderError("AUTH", f"{provider} rejected the credentials or access (HTTP {resp.status})", provider=provider)
            if resp.status == 404:
                raise ProviderError("BAD_RESPONSE", f"{provider} returned HTTP 404", provider=provider)
            last = ProviderError("RATE_LIMIT" if resp.status == 429 else "UNAVAILABLE", f"{provider} returned HTTP {resp.status}", provider=provider)
        if attempt < retries:
            sleep(min(2 ** attempt, 8))
    assert last is not None
    raise last


class RobotsGuard:
    """Refuses a fetch that the site's robots.txt disallows for our user agent (no bypass)."""
    def __init__(self, transport: HttpTransport, user_agent: str) -> None:
        self.transport, self.user_agent, self._cache = transport, user_agent, {}

    def allowed(self, url: str) -> bool:
        parts = urllib.parse.urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        parser = self._cache.get(origin)
        if parser is None:
            parser = urllib.robotparser.RobotFileParser()
            try:
                resp = self.transport.get(f"{origin}/robots.txt", headers={"User-Agent": self.user_agent})
                if resp.status == 200:
                    parser.parse(resp.body.splitlines())
                elif resp.status in (401, 403):
                    parser.disallow_all = True
                else:
                    parser.allow_all = True
            except ProviderError:
                parser.disallow_all = True     # cannot read the policy -> do not fetch
            self._cache[origin] = parser
        return parser.can_fetch(self.user_agent, url)
