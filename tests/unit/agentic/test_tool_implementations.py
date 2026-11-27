"""Tool implementations through the real ScopedToolbox (allowlists, cutoff clamping, no fabrication)."""
import json
from datetime import UTC, date, datetime

import pytest

from finsight.agentic import analytics as an
from finsight.agentic.catalog import build_default_agents
from finsight.agentic.contracts import AgentContext
from finsight.agentic.errors import AgentError, AgentErrorCode
from finsight.agentic.providers.fred import FredClient
from finsight.agentic.providers.http import HttpResponse
from finsight.agentic.providers.market import AlphaVantageProvider
from finsight.agentic.providers.sec import SecEdgarClient
from finsight.agentic.providers.http import RateLimiter
from finsight.agentic.sources import classify_source, prefer_higher_tier
from finsight.agentic.tools import ScopedToolbox
from finsight.agentic.toolimpl import ToolDeps, build_registry


class Routes:
    def __init__(self, routes):
        self.routes, self.calls = routes, []

    def get(self, url, *, params=None, headers=None, timeout=20.0):
        self.calls.append((url, dict(params or {})))
        for k, v in self.routes.items():
            if k in url:
                return HttpResponse(200, v if isinstance(v, str) else json.dumps(v), {})
        return HttpResponse(404, "", {})


CUTOFF = datetime(2024, 6, 1, tzinfo=UTC)
NOW = datetime(2024, 6, 1, 15, 0, tzinfo=UTC)         # a Saturday: market closed
AGENTS = build_default_agents()


def ctx(**kw):
    return AgentContext(research_run_id="r1", execution_id="e1", user_id="u", data_cutoff=kw.pop("cutoff", CUTOFF), **kw)


def box(agent, registry, **kw):
    return ScopedToolbox(AGENTS[agent] if isinstance(AGENTS, dict) else next(a for a in AGENTS if a.agent_id == agent), registry, ctx(**kw))


def test_unconfigured_providers_leave_tools_unimplemented():
    reg = build_registry(ToolDeps(clock=lambda: NOW))
    with pytest.raises(AgentError) as e:
        box("market_intelligence", reg).call("get_latest_quote", {"symbol": "X"})
    assert e.value.code is AgentErrorCode.TOOL_NOT_IMPLEMENTED
    assert box("market_intelligence", reg).call("get_market_status")["is_open"] is False   # pure tool still works


def test_market_tools_clamp_to_cutoff_and_report_quality():
    daily = {"Time Series (Daily)": {"2024-05-31": {"1. open": "10", "2. high": "11", "3. low": "9", "4. close": "10", "5. volume": "1"},
                                     "2024-06-04": {"1. open": "10", "2. high": "11", "3. low": "9", "4. close": "10.5", "5. volume": "1"}}}
    t = Routes({"alphavantage": daily})
    reg = build_registry(ToolDeps(market=AlphaVantageProvider("k", t), clock=lambda: NOW))
    out = box("market_intelligence", reg).call("get_historical_bars", {"symbol": "T", "start": "2024-05-01", "end": "2024-06-30"})
    assert [b["date"] for b in out["bars"]] == ["2024-05-31"]            # the June 4 bar is after the cutoff
    assert out["end_clamped_to_data_cutoff"] == "2024-06-01"


def test_quote_freshness_gate_for_paper_pricing():
    q = {"Global Quote": {"05. price": "10", "07. latest trading day": "2024-05-31", "06. volume": "1", "08. previous close": "9"}}
    reg = build_registry(ToolDeps(market=AlphaVantageProvider("k", Routes({"alphavantage": q})), clock=lambda: NOW))
    out = box("paper_portfolio_operations", reg).call("get_validated_market_quote", {"symbol": "T"})
    assert out["usable_for_paper_pricing"] is True                        # market closed, last close 1 day old
    stale_now = datetime(2024, 7, 1, tzinfo=UTC)
    reg2 = build_registry(ToolDeps(market=AlphaVantageProvider("k", Routes({"alphavantage": q})), clock=lambda: stale_now))
    with pytest.raises(AgentError) as e:
        box("paper_portfolio_operations", reg2, cutoff=stale_now).call("get_validated_market_quote", {"symbol": "T"})
    assert "no validated quote" in str(e.value)


def test_sec_tools_respect_cutoff_and_pit_fundamentals():
    subs = {"filings": {"recent": {"accessionNumber": ["a-1", "a-2"], "filingDate": ["2024-05-03", "2024-08-01"], "reportDate": ["2024-03-30", "2024-06-30"],
                                   "form": ["10-Q", "10-Q"], "primaryDocument": ["q1.htm", "q2.htm"]}}}
    facts = {"facts": {"us-gaap": {"Revenues": {"units": {"USD": [{"end": "2023-12-31", "val": 100, "filed": "2024-02-01", "accn": "x"},
                                                                  {"end": "2024-03-31", "val": 130, "filed": "2024-05-03", "accn": "y"},
                                                                  {"end": "2024-06-30", "val": 999, "filed": "2024-08-01", "accn": "z"}]}}}}}
    t = Routes({"submissions": subs, "companyfacts": facts, "company_tickers": {"0": {"cik_str": 1, "ticker": "T", "title": "T Inc"}}})
    reg = build_registry(ToolDeps(sec=SecEdgarClient("Test me@example.com", t, limiter=RateLimiter(1000))))
    b = box("sec_filing", reg)
    assert [f["accession"] for f in b.call("get_sec_submissions", {"cik": "1"})] == ["a-1"]      # a-2 filed after cutoff
    with pytest.raises(AgentError):
        b.call("get_filing_metadata", {"cik": "1", "accession": "a-2"})
    inc = box("fundamental_analysis", reg).call("get_income_statement", {"cik": "1"})
    assert inc["facts"]["revenue"] == {"2023-12-31": 100.0, "2024-03-31": 130.0}                # 999 is invisible
    assert box("fundamental_analysis", reg).call("calculate_growth_metrics", {"cik": "1"})["latest_vs_previous_period"] == pytest.approx(0.3)


def test_fred_tool_requests_vintage_as_of_cutoff():
    t = Routes({"series/observations": {"observations": [{"realtime_start": "2024-05-01", "realtime_end": "2024-05-01", "date": "2024-04-01", "value": "3.4"}]}})
    reg = build_registry(ToolDeps(fred=FredClient("k", t)))
    out = box("macro_intelligence", reg).call("get_fred_series", {"series_id": "CPI"})
    assert out["observations"][0]["value"] == 3.4
    assert t.calls[0][1]["realtime_start"] == t.calls[0][1]["realtime_end"] == "2024-06-01"


def test_allowlist_still_wins_over_implementation():
    reg = build_registry(ToolDeps(market=AlphaVantageProvider("k", Routes({}))))
    with pytest.raises(AgentError) as e:
        box("news_intelligence", reg).call("get_latest_quote", {"symbol": "X"})
    assert e.value.code is AgentErrorCode.TOOL_NOT_ALLOWED


class FakePlatform:
    def supports(self, tool):
        return tool in {"get_paper_account", "create_paper_order_proposal"}

    def invoke(self, tool, c, args):
        return {"tool": tool, "args": args, "user": c.user_id}


def test_platform_tools_registered_only_when_supported_and_no_submit_tool_exists():
    reg = build_registry(ToolDeps(platform=FakePlatform()))
    assert box("paper_portfolio_operations", reg).call("get_paper_account", {"account_id": "a"})["user"] == "u"
    with pytest.raises(AgentError) as e:
        box("paper_portfolio_operations", reg).call("inspect_paper_order", {"order_id": "o"})
    assert e.value.code is AgentErrorCode.TOOL_NOT_IMPLEMENTED
    assert reg.get("submit_paper_order").implemented is False


class Ev:
    def __init__(self):
        self.rows = {"E1": {"evidence_id": "E1", "source_id": "S1", "title": "10-K", "url": "https://www.sec.gov/x", "text": "Revenue grew 14% to $5.2 billion", "verified": True}}

    def get(self, run_id, eid):
        return self.rows.get(eid)

    def all(self, run_id):
        return list(self.rows.values())


def test_evidence_tools():
    reg = build_registry(ToolDeps(evidence=Ev()))
    b = box("evidence_verification", reg)
    assert b.call("resolve_source", {"evidence_id": "E1"})["source_quality"]["tier"] == 1
    with pytest.raises(AgentError):
        b.call("retrieve_original_chunk", {"evidence_id": "NOPE"})
    assert b.call("assess_semantic_entailment", {"claim": "Revenue grew 14% to $5.2 billion", "evidence_text": "Revenue grew 14% to $5.2 billion"})["verdict"] == "SUPPORTED"
    r = b.call("assess_semantic_entailment", {"claim": "Revenue grew 40% to $9 billion", "evidence_text": "Revenue grew 14% to $5.2 billion"})
    assert r["numbers_not_in_evidence"] and r["verdict"] != "SUPPORTED"


# ---------------------------------------------------------------- analytics and policy
def test_calendar_holidays():
    assert not an.is_trading_day(date(2024, 12, 25)) and not an.is_trading_day(date(2024, 3, 29))      # Christmas, Good Friday
    assert not an.is_trading_day(date(2024, 7, 4)) and not an.is_trading_day(date(2024, 11, 28))
    assert an.is_trading_day(date(2024, 11, 29)) and not an.is_trading_day(date(2024, 6, 22))
    assert an.market_status(datetime(2024, 5, 1, 15, 0, tzinfo=UTC))["is_open"] is True               # 11:00 ET


def test_indicators_and_regression_and_leakage():
    from finsight.agentic.pit import Bar
    bars = [Bar(timestamp=datetime(2024, 1, 1, tzinfo=UTC), open=1, high=1, low=1, close=1, volume=1)]
    assert an.technical_indicators(bars)["sma_20"] is None
    assert an.rsi(list(range(1, 40))) == 100.0
    assert an.max_drawdown([10, 5, 8]) == -0.5
    r = an.regression([1, 2, 3, 4, 5, 6, 7, 8, 9], [2, 4, 6, 8, 10, 12, 14, 16, 18])
    assert r["beta"] == pytest.approx(2) and an.regression([1, 2], [1, 2])["error"]
    assert not an.leakage_check(["return_1d", "future_return"], "target_next_day_return")["passed"]
    assert an.leakage_check(["return_1d"], "target_next_day_return")["passed"]


def test_text_heuristics_are_labelled():
    assert "keyword" in an.classify_event("CEO resigns after SEC probe")["method"]
    assert set(an.classify_event("CEO resigns after SEC probe")["labels"]) >= {"MANAGEMENT", "LEGAL_REGULATORY"}
    items = [{"evidence_id": "A", "text": "Management raises guidance on strong services growth and record margins"},
             {"evidence_id": "B", "text": "Management cuts guidance as services growth weak and margins decline"}]
    assert an.find_conflicts(items)
    g = an.guidance_changes({"revenue": {"low": 10, "high": 12}}, {"revenue": {"low": 11, "high": 13}, "eps": {"low": 1, "high": 2}})
    assert {x["change"] for x in g} == {"RAISED", "ADDED"}
    d = an.paragraph_diff("Old risk about suppliers is serious here. Shared sentence stays in place here.", "New risk about regulation is serious here. Shared sentence stays in place here.")
    assert d["added_count"] == 1 and d["removed_count"] == 1


def test_source_hierarchy():
    assert classify_source("https://www.sec.gov/Archives/x").tier == 1
    assert classify_source("fred").tier == 2
    assert not classify_source("https://www.reddit.com/r/stocks").may_support_factual_claim
    assert classify_source("https://unknown.example/x").tier == 9
    assert prefer_higher_tier("sec_edgar", "https://www.cnbc.com/a") == "sec_edgar"
    assert prefer_higher_tier("https://www.cnbc.com/a", "https://www.wsj.com/b") == "CONFLICT"


def test_pure_quant_helper_tools():
    from datetime import UTC, datetime

    from finsight.agentic import analytics as an
    from finsight.agentic.contracts import AgentContext
    from finsight.agentic.toolimpl import ToolDeps, build_registry

    reg = build_registry(ToolDeps())
    ctx = AgentContext(research_run_id="r", execution_id="e", user_id="u", data_cutoff=datetime(2025, 1, 1, tzinfo=UTC))
    dd = reg.get("calculate_drawdown").fn(ctx, values=[100, 120, 90, 110])
    assert round(dd["max_drawdown"], 4) == -0.25 and round(dd["current_drawdown"], 4) == round(110 / 120 - 1, 4)
    assert reg.get("calculate_drawdown").fn(ctx, values=[100])["max_drawdown"] is None
    cost = reg.get("calculate_transaction_costs").fn(ctx, notional=10_000, fee_bps=5, slippage_bps=10)
    assert cost["total_cost"] == 15.0 and cost["total_bps"] == 15
    cmp = reg.get("compare_benchmark").fn(ctx, returns=[0.02, 0.01, -0.01, 0.03], benchmark_returns=[0.01, 0.01, -0.02, 0.02])
    assert cmp["observations"] == 4 and cmp["mean_excess_return"] > 0 and cmp["beta"] is not None
    assert "needs at least three" in reg.get("compare_benchmark").fn(ctx, returns=[0.1], benchmark_returns=[0.1])["note"]
    bars = [{"date": f"2025-01-{d:02d}", "open": 10, "high": 11, "low": 9, "close": 10, "volume": 1000} for d in range(1, 11)]
    assert reg.get("inspect_liquidity").fn(ctx, bars=bars)["flag"] == "THIN"
    assert an.transaction_costs(0)["total_cost"] == 0
