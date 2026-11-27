"""FRED / ALFRED adapter. ALFRED vintages give what was actually known on a given date."""
from __future__ import annotations

from datetime import UTC, date, datetime

from finsight.agentic.pit import Observation
from finsight.agentic.providers.http import HttpTransport, ProviderError, RateLimiter, checked_get

TREASURY_SERIES = {"3M": "DGS3MO", "2Y": "DGS2", "5Y": "DGS5", "10Y": "DGS10", "30Y": "DGS30"}


def _d(day: str) -> datetime:
    return datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=UTC)


class FredClient:
    name = "fred"
    BASE = "https://api.stlouisfed.org/fred"

    def __init__(self, api_key: str | None, transport: HttpTransport, *, limiter: RateLimiter | None = None) -> None:
        self.api_key, self.transport, self.limiter = api_key, transport, limiter

    def _call(self, path: str, **params: str) -> dict:
        if not self.api_key:
            raise ProviderError("NOT_CONFIGURED", "FRED_API_KEY is not set", provider=self.name)
        data = checked_get(self.transport, f"{self.BASE}/{path}", provider=self.name, limiter=self.limiter,
                           params={**params, "api_key": self.api_key, "file_type": "json"}).json()
        if not isinstance(data, dict) or "error_message" in data:
            raise ProviderError("BAD_RESPONSE", str((data or {}).get("error_message", "unexpected payload"))[:200], provider=self.name)
        return data

    def observations(self, series_id: str, *, start: date | None = None, end: date | None = None,
                     as_of: date | None = None) -> list[Observation]:
        """Latest values. With ``as_of``, returns the vintage known on that date (ALFRED)."""
        params = {"series_id": series_id}
        if start:
            params["observation_start"] = start.isoformat()
        if end:
            params["observation_end"] = end.isoformat()
        if as_of:
            params["realtime_start"] = params["realtime_end"] = as_of.isoformat()
        return self._parse(series_id, self._call("series/observations", **params))

    def vintages(self, series_id: str, *, start: date | None = None) -> list[Observation]:
        """Every revision ever published (realtime window = all time), each with its own first_available_at."""
        params = {"series_id": series_id, "realtime_start": "1776-07-04", "realtime_end": "9999-12-31"}
        if start:
            params["observation_start"] = start.isoformat()
        return self._parse(series_id, self._call("series/observations", **params))

    @staticmethod
    def _parse(series_id: str, data: dict) -> list[Observation]:
        out = []
        for row in data.get("observations", []):
            if row.get("value") in (None, ".", ""):
                continue                     # FRED marks missing values with "."
            out.append(Observation(subject=f"FRED:{series_id}", field="value", value=float(row["value"]), event_time=_d(row["date"]),
                                   first_available_at=_d(row["realtime_start"]), source_published_at=_d(row["realtime_start"]),
                                   vintage=row["realtime_start"], source="fred", source_url=f"https://fred.stlouisfed.org/series/{series_id}"))
        return out

    def release_dates(self, *, start: date, end: date, limit: int = 100) -> list[dict]:
        data = self._call("releases/dates", realtime_start=start.isoformat(), realtime_end=end.isoformat(), include_release_dates_with_no_data="true",
                          limit=str(limit), sort_order="asc")
        return [{"release_id": r["release_id"], "release_name": r.get("release_name", ""), "date": r["date"]} for r in data.get("release_dates", [])
                if start.isoformat() <= r["date"] <= end.isoformat()]

    def treasury_yields(self, *, as_of: date | None = None) -> dict[str, float | None]:
        out: dict[str, float | None] = {}
        for tenor, sid in TREASURY_SERIES.items():
            obs = self.observations(sid, start=(as_of or date.today()).replace(day=1), as_of=as_of)
            out[tenor] = obs[-1].value if obs else None  # type: ignore[assignment]
        return out
