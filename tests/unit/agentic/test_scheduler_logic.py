from datetime import UTC, datetime, timedelta

from finsight.agentic.providers.http import ProviderError
from finsight.agentic.providers.market import Quote
from finsight.agentic.scheduler_logic import (check_subscription, is_due, mark_to_market, validate_schedule, validated_quote)

NOW = datetime(2024, 5, 1, 15, 0, tzinfo=UTC)          # Wednesday 11:00 ET, market open


def q(symbol="T", price=110.0, age_min=5, prev=100.0, resolution="intraday"):
    return Quote(symbol=symbol, price=price, as_of=NOW - timedelta(minutes=age_min), resolution=resolution, previous_close=prev, provider="p")


class Src:
    def __init__(self, quotes):
        self.quotes = quotes

    def quote(self, symbol):
        v = self.quotes[symbol]
        if isinstance(v, Exception):
            raise v
        return v


def test_validated_quote_accepts_fresh_and_rejects_stale_or_failed():
    assert validated_quote(Src({"T": q()}), "T", NOW).usable
    stale = validated_quote(Src({"T": q(age_min=90)}), "T", NOW)
    assert not stale.usable and "old" in stale.issue
    down = validated_quote(Src({"T": ProviderError("UNAVAILABLE", "down")}), "T", NOW)
    assert not down.usable and down.quote is None
    assert not validated_quote(Src({"T": q(price=0.0)}), "T", NOW).usable


def test_mark_to_market_never_uses_unusable_quotes():
    positions = [{"symbol": "A", "quantity": 10, "average_entry_price": 100}, {"symbol": "B", "quantity": 5, "average_entry_price": 50}]
    quotes = {"A": validated_quote(Src({"A": q("A", 110)}), "A", NOW), "B": validated_quote(Src({"B": ProviderError("UNAVAILABLE", "x")}), "B", NOW)}
    m = mark_to_market(positions, 1000.0, quotes, NOW)
    assert m["market_value"] == 1100 and m["equity"] is None and m["complete"] is False
    assert m["skipped"][0]["symbol"] == "B" and m["positions"][0]["unrealised_pnl"] == 100
    full = mark_to_market(positions[:1], 1000.0, {"A": quotes["A"]}, NOW)
    assert full["equity"] == 2100 and full["complete"]


class Ports:
    def __init__(self, fail=()):
        self.fail = set(fail)

    def _chk(self, n):
        if n in self.fail:
            raise ProviderError("UNAVAILABLE", "down")

    def quote(self, symbol):
        self._chk("quote")
        return q(price=108.0)

    def filings_since(self, symbol, since):
        self._chk("filings")
        return [{"form": "8-K", "filing_date": "2024-04-30", "accession": "a1"}]

    def news_since(self, symbol, since):
        return [{"title": "CEO resigns amid SEC probe", "url": "http://n/1"}, {"title": "Nice weather today", "url": "http://n/2"}]

    def upcoming_earnings(self, symbol, within_days):
        return [{"report_date": "2024-05-05"}]


def test_monitoring_alerts_dedupe_keys_and_failures_are_reported():
    monitors = ["price_and_volatility", "sec_filings", "news", "earnings_calendar", "evidence_staleness"]
    alerts, notes = check_subscription("T", monitors, NOW - timedelta(days=1), Ports(), NOW, report_age_days=45)
    kinds = {a.kind for a in alerts}
    assert kinds == {"PRICE_MOVE", "NEW_FILING", "NEWS_EVENT", "EARNINGS_UPCOMING", "STALE_RESEARCH"} and notes == []
    assert sum(a.kind == "NEWS_EVENT" for a in alerts) == 1                      # the weather headline is ignored
    assert len({a.dedupe_key for a in alerts}) == len(alerts)
    alerts2, notes2 = check_subscription("T", monitors, NOW, Ports(fail={"quote", "filings"}), NOW)
    assert "PRICE_MOVE" not in {a.kind for a in alerts2} and len(notes2) == 2
    only, _ = check_subscription("T", ["news"], NOW, Ports(), NOW)
    assert {a.kind for a in only} == {"NEWS_EVENT"}


def test_schedule_validation_blocks_transactions_and_level_1():
    assert validate_schedule("MARK_TO_MARKET", 15, {}, autonomy_level=2) == []
    assert any("current level is 1" in p for p in validate_schedule("MARK_TO_MARKET", 15, {}, autonomy_level=1))
    assert any("order" in p for p in validate_schedule("REFRESH_QUOTES", 15, {"place_order": {}}, autonomy_level=2))
    assert any("at least" in p for p in validate_schedule("REFRESH_QUOTES", 1, {}, autonomy_level=2))
    assert any("unknown" in p for p in validate_schedule("BUY_STOCK", 60, {}, autonomy_level=3))


def test_is_due():
    assert is_due(None, 15, NOW) and not is_due(NOW - timedelta(minutes=5), 15, NOW) and is_due(NOW - timedelta(minutes=16), 15, NOW)
