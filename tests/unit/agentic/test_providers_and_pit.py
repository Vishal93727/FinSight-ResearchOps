"""Provider adapters against MOCKED HTTP (proves parsing and error mapping only, never live service behaviour)
plus the point-in-time contract."""
import json
from datetime import UTC, date, datetime, timedelta

import pytest

from finsight.agentic.pit import Bar, Observation, as_of, check_bars, has_errors, quote_freshness
from finsight.agentic.providers.earnings import AlphaVantageEarnings
from finsight.agentic.providers.fred import FredClient
from finsight.agentic.providers.http import HttpResponse, ProviderError, RateLimiter, RobotsGuard, checked_get
from finsight.agentic.providers.market import AlphaVantageProvider, FallbackMarketData, PolygonProvider
from finsight.agentic.providers.news import AlphaVantageNews, FallbackNews, GdeltNews, fetch_public_article
from finsight.agentic.providers.sec import SecEdgarClient, parse_filing_sections


class FakeTransport:
    def __init__(self, routes):
        self.routes, self.calls = routes, []

    def get(self, url, *, params=None, headers=None, timeout=20.0):
        self.calls.append((url, dict(params or {}), dict(headers or {})))
        for key, resp in self.routes.items():
            if key in url:
                if isinstance(resp, Exception):
                    raise resp
                if isinstance(resp, list):
                    return resp.pop(0)
                return resp
        return HttpResponse(404, "", {})


def ok(payload):
    return HttpResponse(200, payload if isinstance(payload, str) else json.dumps(payload), {})


def dt(y, m, d):
    return datetime(y, m, d, tzinfo=UTC)


# ---------------------------------------------------------------- point in time
def test_as_of_hides_later_knowledge_and_picks_latest_revision():
    def mk(v, avail):
        return Observation(subject="FRED:GDP", field="value", value=v, event_time=dt(2024, 1, 1), first_available_at=avail, source="fred")

    obs = [mk(100, dt(2024, 4, 25)), mk(102, dt(2024, 5, 30)), mk(105, dt(2024, 7, 25))]
    assert as_of(obs, dt(2024, 4, 1)) == []
    assert as_of(obs, dt(2024, 5, 1))[0].value == 100
    assert as_of(obs, dt(2024, 6, 1))[0].value == 102
    assert as_of(obs, dt(2025, 1, 1))[0].value == 105


def test_as_of_excludes_future_events():
    o = Observation(subject="X", field="close", value=1, event_time=dt(2024, 6, 1), first_available_at=dt(2024, 1, 1), source="t")
    assert as_of([o], dt(2024, 3, 1)) == []


def test_bar_quality_checks():
    good = [Bar(timestamp=dt(2024, 1, d), open=10, high=11, low=9, close=10.5, volume=1) for d in (2, 3, 4)]
    assert check_bars("X", good) == []
    bad = good + [Bar(timestamp=dt(2024, 1, 4), open=10, high=9, low=11, close=-1, volume=-5)]
    codes = {i.code for i in check_bars("X", bad)}
    assert {"NON_POSITIVE_PRICE", "DUPLICATE_TIMESTAMP"} <= codes
    assert has_errors(check_bars("X", []))
    jump = [good[0], Bar(timestamp=dt(2024, 1, 3), open=20, high=21, low=19, close=20, volume=1)]
    assert "EXTREME_MOVE" in {i.code for i in check_bars("X", jump)}
    gap = [good[0], Bar(timestamp=dt(2024, 2, 20), open=10, high=11, low=9, close=10, volume=1)]
    assert "GAP" in {i.code for i in check_bars("X", gap)}


def test_quote_freshness():
    now = dt(2024, 5, 1)
    assert quote_freshness(now - timedelta(minutes=5), now) is None
    assert quote_freshness(now - timedelta(hours=3), now).code == "STALE_QUOTE"
    assert quote_freshness(now + timedelta(minutes=5), now).code == "FUTURE_QUOTE"


# ---------------------------------------------------------------- http layer
def test_checked_get_maps_errors_and_retries():
    t = FakeTransport({"x": [HttpResponse(429, "", {}), ok({"a": 1})]})
    assert checked_get(t, "http://x", provider="p", sleep=lambda s: None).json() == {"a": 1}
    with pytest.raises(ProviderError) as e:
        checked_get(FakeTransport({"x": HttpResponse(403, "", {})}), "http://x", provider="p")
    assert e.value.code == "AUTH"
    with pytest.raises(ProviderError) as e:
        checked_get(FakeTransport({"x": HttpResponse(500, "", {})}), "http://x", provider="p", retries=1, sleep=lambda s: None)
    assert e.value.code == "UNAVAILABLE"


def test_rate_limiter_sleeps():
    slept, now = [], [0.0]
    lim = RateLimiter(2, clock=lambda: now[0], sleep=lambda s: slept.append(s))
    lim.wait()
    lim.wait()
    assert slept and slept[0] == pytest.approx(0.5)


def test_robots_guard_and_article_fetch_refuse_disallowed_and_paywalled():
    robots = "User-agent: *\nDisallow: /private\n"
    t = FakeTransport({"robots.txt": ok(robots), "/public": ok("<html><script>x()</script><p>Hello world</p></html>"), "/paywall": HttpResponse(402, "", {})})
    g = RobotsGuard(t, "ua")
    assert fetch_public_article("https://s.com/public", t, g, "ua") == "Hello world"
    with pytest.raises(ProviderError) as e:
        fetch_public_article("https://s.com/private/a", t, g, "ua")
    assert e.value.code == "FORBIDDEN"
    with pytest.raises(ProviderError) as e:
        fetch_public_article("https://s.com/paywall", t, g, "ua")
    assert "not bypassed" in str(e.value)
    t2 = FakeTransport({"robots.txt": HttpResponse(403, "", {})})
    assert RobotsGuard(t2, "ua").allowed("https://z.com/a") is False


# ---------------------------------------------------------------- market
AV_QUOTE = {"Global Quote": {"01. symbol": "TEST", "05. price": "123.45", "06. volume": "1000", "07. latest trading day": "2024-05-01", "08. previous close": "120.00"}}
AV_DAILY = {"Time Series (Daily)": {"2024-05-02": {"1. open": "10", "2. high": "12", "3. low": "9", "4. close": "11", "5. volume": "100"},
                                     "2024-05-01": {"1. open": "9", "2. high": "11", "3. low": "8", "4. close": "10", "5. volume": "90"}}}


def test_alpha_vantage_quote_and_bars():
    t = FakeTransport({"alphavantage": [ok(AV_QUOTE), ok(AV_DAILY)]})
    p = AlphaVantageProvider("k", t)
    q = p.quote("test")
    assert q.price == 123.45 and q.resolution == "daily_close" and q.as_of.date() == date(2024, 5, 1) and q.previous_close == 120
    bars = p.bars("TEST", date(2024, 5, 1), date(2024, 5, 2))
    assert [b.close for b in bars] == [10, 11]
    assert t.calls[0][1]["apikey"] == "k"


def test_alpha_vantage_errors():
    with pytest.raises(ProviderError) as e:
        AlphaVantageProvider(None, FakeTransport({})).quote("X")
    assert e.value.code == "NOT_CONFIGURED"
    with pytest.raises(ProviderError) as e:
        AlphaVantageProvider("k", FakeTransport({"alphavantage": ok({"Note": "rate limit hit"})})).quote("X")
    assert e.value.code == "RATE_LIMIT"
    with pytest.raises(ProviderError) as e:
        AlphaVantageProvider("k", FakeTransport({"alphavantage": ok({"Error Message": "bad symbol"})})).quote("X")
    assert e.value.code == "BAD_RESPONSE"


def test_polygon_and_fallback_never_fabricates():
    t = FakeTransport({"/prev": ok({"status": "OK", "results": [{"c": 50.5, "t": 1714521600000, "v": 10}]}),
                       "/range/": ok({"status": "OK", "results": [{"t": 1714521600000, "o": 1, "h": 2, "l": 0.5, "c": 1.5, "v": 3}]})})
    poly = PolygonProvider("k", t)
    assert poly.quote("X").price == 50.5
    assert poly.bars("X", date(2024, 5, 1), date(2024, 5, 2))[0].high == 2
    fb = FallbackMarketData([AlphaVantageProvider(None, t), poly])
    assert fb.quote("X").provider == "polygon"           # first provider unconfigured -> next
    with pytest.raises(ProviderError) as e:
        FallbackMarketData([AlphaVantageProvider(None, t)]).quote("X")
    assert e.value.code == "UNAVAILABLE"                 # no synthetic price when everything fails
    with pytest.raises(ProviderError):
        FallbackMarketData([]).quote("X")


# ---------------------------------------------------------------- news
def test_news_adapters_and_dedupe():
    av = {"feed": [{"title": "TestCo beats estimates", "url": "http://a/1", "time_published": "20240501T123000", "source": "A", "summary": "s", "overall_sentiment_score": 0.2},
                   {"title": "TestCo Beats Estimates!", "url": "http://b/2", "time_published": "20240501T130000", "source": "B"}, {"bad": "row"}]}
    t = FakeTransport({"alphavantage": ok(av), "gdeltproject": ok({"articles": [{"title": "G", "url": "http://g", "seendate": "20240501T123000Z", "domain": "g.com"}]})})
    items = FallbackNews([AlphaVantageNews("k", t)]).search("TEST")
    assert len(items) == 1 and items[0].sentiment == 0.2 and items[0].published_at == dt(2024, 5, 1).replace(hour=12, minute=30)
    assert GdeltNews(t).search("TestCo")[0].source == "g.com"
    assert GdeltNews(FakeTransport({"gdelt": ok("No articles matched")})).search("zzz") == []
    with pytest.raises(ProviderError) as e:
        FallbackNews([AlphaVantageNews(None, t)]).search("X")
    assert e.value.code == "UNAVAILABLE"


# ---------------------------------------------------------------- sec
SUBS = {"filings": {"recent": {"accessionNumber": ["0000320193-24-000001", "0000320193-24-000002"], "filingDate": ["2024-05-03", "2024-02-01"],
                               "reportDate": ["2024-03-30", ""], "form": ["10-Q", "8-K"], "primaryDocument": ["q.htm", "k.htm"]}}}
FACTS = {"facts": {"us-gaap": {"Revenues": {"units": {"USD": [{"end": "2023-12-31", "val": 100, "filed": "2024-02-01", "accn": "a1"},
                                                              {"end": "2023-12-31", "val": 101, "filed": "2024-05-03", "accn": "a2"}]}}}}}


def test_sec_client_resolution_filings_and_pit_fundamentals():
    t = FakeTransport({"company_tickers": ok({"0": {"cik_str": 320193, "ticker": "TEST", "title": "Test Inc"}}), "submissions/CIK": ok(SUBS),
                       "companyfacts": ok(FACTS), "q.htm": ok("<p>Item 1A. Risk Factors text here that is long enough</p><p>Item 2. Properties</p>")})
    c = SecEdgarClient("Tester me@example.com", t, limiter=RateLimiter(1000))
    assert c.resolve_cik("test") == ("0000320193", "Test Inc")
    filings = c.submissions("320193", forms=("10-Q",))
    assert len(filings) == 1 and filings[0].url == "https://www.sec.gov/Archives/edgar/data/320193/000032019324000001/q.htm"
    assert "Risk Factors" in c.download(filings[0])
    obs = c.fundamentals("320193", symbol="TEST")
    assert len(obs) == 2
    assert as_of(obs, dt(2024, 3, 1))[0].value == 100      # restatement filed in May is invisible in March
    assert as_of(obs, dt(2024, 6, 1))[0].value == 101
    assert t.calls[0][2]["User-Agent"].startswith("Tester")
    with pytest.raises(ProviderError):
        SecEdgarClient("anonymous", t)
    secs = parse_filing_sections("Item 1A. Risk\nshort Item 1A. Risk Factors long long long long text Item 2. Properties tail")
    assert "ITEM_1A" in secs and "long long" in secs["ITEM_1A"]


# ---------------------------------------------------------------- fred
def test_fred_observations_vintages_and_missing_values():
    rows = {"observations": [{"realtime_start": "2024-02-01", "realtime_end": "2024-03-01", "date": "2024-01-01", "value": "3.1"},
                             {"realtime_start": "2024-03-01", "realtime_end": "9999-12-31", "date": "2024-01-01", "value": "3.3"},
                             {"realtime_start": "2024-03-01", "realtime_end": "9999-12-31", "date": "2024-02-01", "value": "."}]}
    t = FakeTransport({"series/observations": ok(rows)})
    f = FredClient("k", t)
    obs = f.vintages("CPI")
    assert len(obs) == 2 and "." not in [o.value for o in obs]
    assert t.calls[0][1]["realtime_start"] == "1776-07-04"
    assert as_of(obs, dt(2024, 2, 15))[0].value == 3.1 and as_of(obs, dt(2024, 4, 1))[0].value == 3.3
    f.observations("CPI", as_of=date(2024, 2, 15))
    assert t.calls[-1][1]["realtime_start"] == t.calls[-1][1]["realtime_end"] == "2024-02-15"
    with pytest.raises(ProviderError) as e:
        FredClient(None, t).observations("CPI")
    assert e.value.code == "NOT_CONFIGURED"
    with pytest.raises(ProviderError):
        FredClient("k", FakeTransport({"series": ok({"error_message": "Bad Request"})})).observations("X")


# ---------------------------------------------------------------- earnings
def test_earnings_calendar_and_history():
    csv_body = "symbol,name,reportDate,fiscalDateEnding,estimate,currency\nTEST,Test,2024-07-25,2024-06-30,1.25,USD\n"
    t = FakeTransport({"alphavantage": [ok(csv_body), ok({"quarterlyEarnings": [{"reportedDate": "2024-04-25", "fiscalDateEnding": "2024-03-31", "reportedEPS": "1.1", "estimatedEPS": "1.0"}]})]})
    e = AlphaVantageEarnings("k", t)
    cal = e.calendar("test")
    assert cal[0].report_date == date(2024, 7, 25) and cal[0].eps_estimate == 1.25
    h = e.history("test")
    assert h[0].eps_actual == 1.1
    with pytest.raises(ProviderError):
        AlphaVantageEarnings(None, t).calendar("X")
