"""Concrete implementations of the declared agent tools.

Provider-backed tools are registered only when their provider is configured; platform-backed tools
(database, experiments, backtests, paper broker, governance, outcomes, reports) are registered only
when a ``PlatformGateway`` supplies them. Anything else stays declared-but-unimplemented and fails
with TOOL_NOT_IMPLEMENTED instead of returning invented data.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any, Protocol

from finsight.agentic import analytics as an
from finsight.agentic.contracts import AgentContext
from finsight.agentic.errors import AgentError, AgentErrorCode
from finsight.agentic.pit import Bar, Observation, as_of, check_bars, quote_freshness, utc
from finsight.agentic.providers.earnings import AlphaVantageEarnings, PolygonCorporateActions
from finsight.agentic.providers.fred import FredClient
from finsight.agentic.providers.http import HttpTransport, ProviderError, RobotsGuard
from finsight.agentic.providers.market import MarketDataProvider
from finsight.agentic.providers.news import NewsProvider, detect_duplicates, fetch_public_article, strip_html
from finsight.agentic.providers.sec import Filing, SecEdgarClient, parse_filing_sections
from finsight.agentic.sources import classify_source
from finsight.agentic.tools import ToolRegistry, default_registry

PLATFORM_TOOLS = frozenset({
    "get_data_snapshot", "inspect_feature_lineage", "get_available_features", "create_experiment_proposal", "get_experiment_data",
    "select_model_candidates", "execute_training_job", "compare_baselines", "evaluate_walk_forward", "inspect_feature_importance", "record_mlflow_run",
    "get_approved_hypothesis", "get_strategy_config", "run_backtest", "compare_benchmark", "calculate_transaction_costs", "calculate_drawdown",
    "run_parameter_sensitivity", "get_portfolio_exposure", "get_strategy_risk_metrics", "run_deterministic_risk_check", "inspect_concentration",
    "inspect_liquidity", "run_scenario_analysis", "get_model_lineage", "get_evaluation_history", "inspect_approval_status", "inspect_model_documentation",
    "create_promotion_request", "create_rollback_proposal", "get_paper_account", "get_paper_positions", "calculate_paper_order_preview",
    "create_paper_order_proposal", "inspect_paper_order", "reconcile_paper_account", "get_original_prediction", "get_market_outcome",
    "calculate_prediction_error", "calculate_realised_performance", "calculate_model_drift", "create_follow_up_suggestion",
    "retrieve_verified_agent_reports", "retrieve_research_evidence", "retrieve_experiment_results", "retrieve_risk_assessment", "generate_report", "save_report_version",
})


class PlatformGateway(Protocol):
    """Database/service-backed capabilities. Implemented in ``backend/app/services/agentic_platform.py``."""
    def supports(self, tool: str) -> bool: ...
    def invoke(self, tool: str, ctx: AgentContext, arguments: dict[str, Any]) -> Any: ...


class EvidenceLookup(Protocol):
    def get(self, run_id: str, evidence_id: str) -> dict | None: ...
    def all(self, run_id: str) -> list[dict]: ...


class RunArtifacts(Protocol):
    def get(self, run_id: str, node: str) -> dict: ...


@dataclass
class ToolDeps:
    transport: HttpTransport | None = None
    user_agent: str = "FinSightResearchOps contact@example.com"
    market: MarketDataProvider | None = None
    news: NewsProvider | None = None
    sec: SecEdgarClient | None = None
    fred: FredClient | None = None
    earnings: AlphaVantageEarnings | None = None
    actions: PolygonCorporateActions | None = None
    evidence: EvidenceLookup | None = None
    artifacts: RunArtifacts | None = None
    platform: PlatformGateway | None = None
    clock: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))


def _wrap(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Map provider failures to AgentError so the model sees a clear, non-retryable tool failure."""
    def run(ctx: AgentContext, **kw: Any) -> Any:
        try:
            return fn(ctx, **kw)
        except ProviderError as exc:
            raise AgentError(AgentErrorCode.TOOL_FAILED, f"{exc.provider or 'provider'} {exc.code}: {exc}", retryable=False) from exc
    run.__name__ = fn.__name__
    return run


def _bar_dict(b: Bar) -> dict:
    return {"date": b.timestamp.date().isoformat(), "open": b.open, "high": b.high, "low": b.low, "close": b.close, "volume": b.volume}


def _clamp_end(ctx: AgentContext, end: str | None) -> date:
    cutoff = utc(ctx.data_cutoff).date()
    return min(date.fromisoformat(end), cutoff) if end else cutoff


def build_registry(deps: ToolDeps) -> ToolRegistry:
    reg = default_registry()
    now = deps.clock

    def tool(name: str, fn: Callable[..., Any], *, wrap: bool = True) -> None:
        reg.register(name, _wrap(fn) if wrap else fn)

    # ------------------------------------------------------------ pure tools (always available)
    tool("get_market_calendar", lambda ctx, start=None, end=None: [
        {"date": (d := date.fromisoformat(start or utc(ctx.data_cutoff).date().isoformat()) + timedelta(days=i)).isoformat(), "is_trading_day": an.is_trading_day(d)}
        for i in range(0, min(((date.fromisoformat(end) - date.fromisoformat(start)).days + 1) if start and end else 14, 366))])
    tool("get_market_status", lambda ctx: an.market_status(now()))
    tool("calculate_technical_indicators", lambda ctx, bars: an.technical_indicators(
        [Bar(timestamp=datetime.fromisoformat(b["date"]).replace(tzinfo=UTC), open=b["open"], high=b["high"], low=b["low"], close=b["close"], volume=b.get("volume")) for b in bars]))
    tool("inspect_quote_freshness", lambda ctx, quote_time, market_open=True: (lambda i: {"fresh": i is None, "issue": i.model_dump() if i else None})(
        quote_freshness(datetime.fromisoformat(quote_time), now(), market_open=market_open)))

    def macro_changes(ctx: AgentContext, observations: list[dict]) -> dict:
        def day(o: dict) -> datetime:
            return datetime.fromisoformat(o["date"]).replace(tzinfo=UTC)
        return an.changes([Observation(subject="x", field="value", value=o["value"], event_time=day(o), first_available_at=day(o), source="input") for o in observations])
    tool("calculate_macro_changes", macro_changes)
    tool("calculate_sector_sensitivity", lambda ctx, asset_returns, factor_changes: an.regression(factor_changes, asset_returns))
    tool("extract_entities", lambda ctx, text: an.extract_entities(text))
    tool("classify_news_events", lambda ctx, text: an.classify_event(text))
    tool("parse_article", lambda ctx, html: {"text": strip_html(html)[:20_000]})
    tool("detect_duplicates", lambda ctx, items: _dedupe_dicts(items))
    tool("retrieve_source_metadata", lambda ctx, source: (lambda a: {"tier": a.tier, "description": a.description, "may_support_factual_claim": a.may_support_factual_claim, "reason": a.reason})(classify_source(source)))
    tool("assess_source_quality", lambda ctx, source: (lambda a: {"tier": a.tier, "description": a.description, "may_support_factual_claim": a.may_support_factual_claim, "reason": a.reason})(classify_source(source)))
    tool("assess_semantic_entailment", lambda ctx, claim, evidence_text: an.lexical_support(claim, evidence_text))
    tool("identify_conflicting_evidence", lambda ctx, items: an.find_conflicts(items))
    tool("compare_management_guidance", lambda ctx, prior, current: an.guidance_changes(prior, current))
    tool("run_leakage_checks", lambda ctx, features, target, feature_dates=None: an.leakage_check(features, target, feature_dates, utc(ctx.data_cutoff).date().isoformat()))
    tool("calculate_feature_statistics", lambda ctx, values: an.feature_statistics(values))
    tool("compare_bullish_evidence", lambda ctx, items: [i for i in items if an.polarity(i["text"]) == "BULLISH"])
    tool("compare_bearish_evidence", lambda ctx, items: [i for i in items if an.polarity(i["text"]) == "BEARISH"])
    tool("compare_filing_versions", lambda ctx, old_text, new_text: an.paragraph_diff(old_text, new_text))
    tool("locate_risk_factor_changes", lambda ctx, old_filing_text, new_filing_text: an.paragraph_diff(
        parse_filing_sections(old_filing_text).get("ITEM_1A", old_filing_text), parse_filing_sections(new_filing_text).get("ITEM_1A", new_filing_text)))
    tool("calculate_drawdown", lambda ctx, values: an.drawdown_series(values))
    tool("calculate_transaction_costs", lambda ctx, notional, fee_bps=5.0, slippage_bps=5.0, side="BUY": an.transaction_costs(float(notional), float(fee_bps), float(slippage_bps), side))
    tool("compare_benchmark", lambda ctx, returns, benchmark_returns: an.benchmark_comparison(returns, benchmark_returns))
    tool("inspect_liquidity", lambda ctx, bars, window=20: an.liquidity_profile(
        [Bar(timestamp=datetime.fromisoformat(b["date"]).replace(tzinfo=UTC), open=b["open"], high=b["high"], low=b["low"], close=b["close"], volume=b.get("volume")) for b in bars], int(window)))
    tool("get_transcript_if_licensed", lambda ctx, symbol=None: {"available": False, "reason": "no licensed transcript provider is configured; transcripts are not scraped"})

    def validate_hypothesis(ctx: AgentContext, proposal: dict) -> dict:
        from finsight.research.agents.hypothesis import HypothesisProposal, review_methodology
        p = HypothesisProposal(**{**proposal, "features": tuple(proposal.get("features", ())), "evidence": tuple(proposal.get("evidence", ()))})
        verdict = review_methodology(p)
        return {"passed": verdict.passed, "issues": list(verdict.issues)}
    tool("validate_hypothesis", validate_hypothesis)

    # ------------------------------------------------------------ evidence store
    if deps.evidence is not None:
        ev = deps.evidence

        def retrieve_original_chunk(ctx: AgentContext, evidence_id: str) -> dict:
            row = ev.get(ctx.research_run_id, evidence_id)
            if row is None:
                raise AgentError(AgentErrorCode.TOOL_FAILED, f"unknown evidence id {evidence_id!r}", retryable=False)
            return row

        def resolve_source(ctx: AgentContext, evidence_id: str) -> dict:
            row = retrieve_original_chunk(ctx, evidence_id)
            return {"source_id": row.get("source_id"), "title": row.get("title"), "url": row.get("url"), "source_quality": classify_source(row.get("url") or row.get("provider") or "")}

        tool("retrieve_original_chunk", retrieve_original_chunk)
        tool("resolve_source", lambda ctx, evidence_id: (lambda r: {**r, "source_quality": r["source_quality"].__dict__})(resolve_source(ctx, evidence_id)))
        tool("retrieve_verified_findings", lambda ctx: [r for r in ev.all(ctx.research_run_id) if r.get("verified")])
        tool("retrieve_research_evidence", lambda ctx: ev.all(ctx.research_run_id))
    if deps.artifacts is not None:
        arts = deps.artifacts

        def generate_report(ctx: AgentContext) -> dict:
            from finsight.agentic.handlers_pipeline import build_report
            state = getattr(arts, "state", lambda _r: None)(ctx.research_run_id)
            if state is None:
                raise AgentError(AgentErrorCode.TOOL_FAILED, "no run state available to build a report from", retryable=False)
            return build_report(state)

        tool("generate_report", generate_report)
        tool("retrieve_verified_agent_reports", lambda ctx: {k: arts.get(ctx.research_run_id, k) for k in
                                                              ("parallel_specialist_analysis", "thesis_synthesis", "quantitative_hypothesis_generation")})
        tool("identify_thesis_catalysts", lambda ctx: _catalysts(arts.get(ctx.research_run_id, "earnings_and_events_collection"), arts.get(ctx.research_run_id, "news_collection")))
        tool("identify_invalidation_conditions", lambda ctx: _invalidations(arts.get(ctx.research_run_id, "evidence_retrieval")))
        tool("create_thesis_hypothesis", lambda ctx, title, thesis, evidence_ids: {"proposal_only": True, "title": title, "thesis": thesis,
                                                                              "evidence_ids": list(evidence_ids), "status": "PROPOSED",
                                                                              "note": "a proposal; approval is a human action and is not available to agents"})

    # ------------------------------------------------------------ market
    if deps.market is not None:
        m = deps.market

        def bars(ctx: AgentContext, symbol: str, start: str | None = None, end: str | None = None) -> dict:
            e = _clamp_end(ctx, end)
            s = date.fromisoformat(start) if start else e - timedelta(days=365)
            got = [b for b in m.bars(symbol, s, e) if b.timestamp <= utc(ctx.data_cutoff)]
            issues = check_bars(symbol, got)
            return {"symbol": symbol.upper(), "provider": getattr(m, "last_provider", m.name), "end_clamped_to_data_cutoff": e.isoformat(), "bars": [_bar_dict(b) for b in got],
                    "quality_issues": [i.model_dump() for i in issues]}

        def quote(ctx: AgentContext, symbol: str) -> dict:
            q = m.quote(symbol)
            if q.as_of > utc(ctx.data_cutoff) + timedelta(minutes=1) and ctx.data_cutoff < now() - timedelta(minutes=5):
                raise AgentError(AgentErrorCode.TOOL_FAILED, "quote is newer than this run's data cutoff", retryable=False)
            issue = quote_freshness(q.as_of, now(), market_open=an.market_status(now())["is_open"])
            return {**q.model_dump(mode="json"), "freshness_issue": issue.model_dump() if issue else None, "usable_for_paper_pricing": issue is None}

        tool("get_latest_quote", quote)
        tool("get_historical_bars", bars)
        tool("get_benchmark_data", lambda ctx, benchmark="SPY", start=None, end=None: bars(ctx, benchmark, start, end))

        def market_outcome(ctx: AgentContext, symbol: str, forecast_date: str, horizon_sessions: int = 1, benchmark: str = "SPY") -> dict:
            """Realised return from stored provider bars, to help record an outcome. Uses only bars at or before the data cutoff."""
            start = date.fromisoformat(forecast_date)
            end = _clamp_end(ctx, None)
            got = {b["date"]: b["close"] for b in bars(ctx, symbol, start.isoformat(), end.isoformat())["bars"]}
            days = sorted(got)
            if start.isoformat() not in got:
                raise AgentError(AgentErrorCode.TOOL_FAILED, f"no bar on forecast date {forecast_date}", retryable=False)
            i = days.index(start.isoformat())
            if i + horizon_sessions >= len(days):
                raise AgentError(AgentErrorCode.TOOL_FAILED, "the horizon has not elapsed at the data cutoff", retryable=False)
            r = got[days[i + horizon_sessions]] / got[days[i]] - 1
            out = {"symbol": symbol.upper(), "forecast_date": days[i], "realised_date": days[i + horizon_sessions], "horizon_sessions": horizon_sessions, "realised_return": r,
                   "provider": getattr(m, "last_provider", m.name)}
            try:
                bg = {b["date"]: b["close"] for b in bars(ctx, benchmark, start.isoformat(), end.isoformat())["bars"]}
                out["benchmark_return"] = bg[days[i + horizon_sessions]] / bg[days[i]] - 1
            except (KeyError, ProviderError, AgentError):
                out["benchmark_return"] = None
            return out

        tool("get_market_outcome", market_outcome)
        tool("get_validated_market_quote", lambda ctx, symbol: (lambda q: q if q["usable_for_paper_pricing"] else (_ for _ in ()).throw(
            AgentError(AgentErrorCode.TOOL_FAILED, f"no validated quote for {symbol}: {q['freshness_issue']}", retryable=False)))(quote(ctx, symbol)))

    # ------------------------------------------------------------ news
    if deps.news is not None:
        n = deps.news
        tool("search_financial_news", lambda ctx, query, limit=20: [i.model_dump(mode="json") for i in n.search(query, limit=min(int(limit), 50))
                                                                     if i.published_at <= utc(ctx.data_cutoff)])
    if deps.transport is not None:
        guard, t, ua = RobotsGuard(deps.transport, deps.user_agent), deps.transport, deps.user_agent
        tool("fetch_public_article", lambda ctx, url: {"url": url, "text": fetch_public_article(url, t, guard, ua), "robots_checked": True})

    # ------------------------------------------------------------ sec
    if deps.sec is not None:
        sec = deps.sec

        def filings(ctx: AgentContext, cik: str, forms: list[str] | None = None, limit: int = 20) -> list[Filing]:
            return [f for f in sec.submissions(cik, forms=tuple(forms) if forms else None, limit=limit) if f.filing_date <= utc(ctx.data_cutoff)]

        def find(ctx: AgentContext, cik: str, accession: str) -> Filing:
            for f in filings(ctx, cik, limit=200):
                if f.accession == accession:
                    return f
            raise AgentError(AgentErrorCode.TOOL_FAILED, f"filing {accession} not found at or before the data cutoff", retryable=False)

        def facts(ctx: AgentContext, cik: str) -> list:
            return as_of(sec.fundamentals(cik), ctx.data_cutoff)

        tool("resolve_company_cik", lambda ctx, ticker: dict(zip(("cik", "name"), sec.resolve_cik(ticker), strict=True)))
        tool("resolve_instrument", lambda ctx, symbol: dict(zip(("cik", "name"), sec.resolve_cik(symbol), strict=True), symbol=symbol.upper(), resolved_by="sec_company_tickers"))
        tool("get_sec_submissions", lambda ctx, cik, forms=None, limit=20: [f.model_dump(mode="json") for f in filings(ctx, cik, forms, limit)])
        tool("get_filing_metadata", lambda ctx, cik, accession: find(ctx, cik, accession).model_dump(mode="json"))
        tool("download_sec_filing", lambda ctx, cik, accession: (lambda f: {"filing": f.model_dump(mode="json"), "text": sec.download(f, max_chars=120_000)})(find(ctx, cik, accession)))
        tool("parse_filing_sections", lambda ctx, text: {k: v[:20_000] for k, v in parse_filing_sections(text).items()})
        tool("search_company_announcements", lambda ctx, cik, limit=15: [f.model_dump(mode="json") for f in filings(ctx, cik, ["8-K", "6-K"], limit)])
        tool("get_earnings_release", lambda ctx, cik, limit=4: [f.model_dump(mode="json") for f in filings(ctx, cik, ["8-K"], 40)][:limit])
        tool("get_insider_transactions_if_available", lambda ctx, cik, limit=20: [f.model_dump(mode="json") for f in filings(ctx, cik, ["4"], limit)])

        def xbrl(ctx: AgentContext, cik: str, items: list[str] | None = None) -> dict:
            out: dict[str, dict[str, float]] = {}
            for o in facts(ctx, cik):
                if not items or o.field in items:
                    out.setdefault(o.field, {})[o.event_time.date().isoformat()] = o.value  # type: ignore[assignment]
            return {"as_of_data_cutoff": utc(ctx.data_cutoff).isoformat(), "point_in_time": "values reflect what had been filed by the cutoff", "facts": out}

        def statement(labels: tuple[str, ...]) -> Callable[..., dict]:
            return lambda ctx, cik: xbrl(ctx, cik, list(labels))

        tool("get_xbrl_company_facts", xbrl)
        tool("get_income_statement", statement(("revenue", "gross_profit", "operating_income", "net_income", "eps_diluted")))
        tool("get_balance_sheet", statement(("total_assets", "total_liabilities", "equity", "cash", "long_term_debt", "shares_outstanding")))
        tool("get_cash_flow_statement", statement(("operating_cash_flow", "capex")))

        def latest_values(ctx: AgentContext, cik: str) -> dict[str, float | None]:
            latest: dict[str, float | None] = {}
            by: dict[str, Any] = {}
            for o in facts(ctx, cik):
                if o.field not in by or o.event_time > by[o.field].event_time:
                    by[o.field] = o
            for k, o in by.items():
                latest[k] = o.value  # type: ignore[assignment]
            return latest

        def price_of(ctx: AgentContext, symbol: str | None) -> float | None:
            if deps.market is None or not symbol:
                return None
            try:
                return deps.market.quote(symbol).price
            except ProviderError:
                return None

        tool("get_financial_ratios", lambda ctx, cik, symbol=None: an.ratios(latest_values(ctx, cik), price_of(ctx, symbol)))
        tool("calculate_valuation_metrics", lambda ctx, cik, symbol: {k: v for k, v in an.ratios(latest_values(ctx, cik), price_of(ctx, symbol)).items()
                                                                       if k in ("market_cap", "price_to_earnings", "price_to_sales", "note")})
        tool("calculate_profitability_metrics", lambda ctx, cik: {k: v for k, v in an.ratios(latest_values(ctx, cik)).items()
                                                                   if k in ("gross_margin", "operating_margin", "net_margin", "return_on_equity", "return_on_assets", "note")})
        tool("calculate_growth_metrics", lambda ctx, cik, metric="revenue": an.growth(an.annual_series(facts(ctx, cik), ctx.data_cutoff, metric)))
        tool("compare_company_peers", lambda ctx, ciks, symbols=None: {c: {k: v for k, v in an.ratios(latest_values(ctx, c)).items() if k != "note"} for c in list(ciks)[:6]})

    # ------------------------------------------------------------ macro
    if deps.fred is not None:
        fred = deps.fred

        def series(ctx: AgentContext, series_id: str, start: str | None = None, end: str | None = None) -> dict:
            obs = fred.observations(series_id, start=date.fromisoformat(start) if start else None, end=min(_clamp_end(ctx, end), utc(ctx.data_cutoff).date()),
                                    as_of=utc(ctx.data_cutoff).date())
            return {"series_id": series_id, "as_of": utc(ctx.data_cutoff).date().isoformat(), "vintage_note": "values are those known at the data cutoff (ALFRED)",
                    "observations": [{"date": o.event_time.date().isoformat(), "value": o.value, "vintage": o.vintage} for o in obs]}

        tool("get_fred_series", series)
        tool("get_alfred_vintage", lambda ctx, series_id, vintage_date: [{"date": o.event_time.date().isoformat(), "value": o.value, "vintage": o.vintage}
                                                                        for o in fred.observations(series_id, as_of=min(date.fromisoformat(vintage_date), utc(ctx.data_cutoff).date()))])
        tool("get_economic_release_calendar", lambda ctx, start=None, end=None: fred.release_dates(start=date.fromisoformat(start) if start else utc(ctx.data_cutoff).date(),
                                                                                                   end=date.fromisoformat(end) if end else utc(ctx.data_cutoff).date() + timedelta(days=30)))
        tool("get_treasury_yields", lambda ctx: fred.treasury_yields(as_of=utc(ctx.data_cutoff).date()))

    # ------------------------------------------------------------ earnings and actions
    if deps.earnings is not None:
        e = deps.earnings
        tool("get_earnings_calendar", lambda ctx, symbol, horizon="3month": [x.model_dump(mode="json") for x in e.calendar(symbol, horizon)])
    if deps.actions is not None:
        a = deps.actions
        tool("get_dividend_events", lambda ctx, symbol: a.dividends(symbol))
        tool("get_corporate_actions", lambda ctx, symbol: {"dividends": a.dividends(symbol), "splits": a.splits(symbol)})

    # ------------------------------------------------------------ platform (database/services)
    if deps.platform is not None:
        gw = deps.platform
        for name in sorted(PLATFORM_TOOLS):
            if gw.supports(name) and reg.get(name) is not None and not reg.get(name).implemented:
                # Proposal tools only create PENDING proposals; approval and order submission are human-only and on no allowlist.
                reg.register(name, (lambda tool_name: lambda ctx, **kw: gw.invoke(tool_name, ctx, kw))(name))
    return reg


def _dedupe_dicts(items: list[dict]) -> list[dict]:
    from finsight.agentic.providers.news import NewsItem
    keep = detect_duplicates([NewsItem(title=i["title"], url=i.get("url", ""), source=i.get("source", ""), published_at=datetime.now(UTC), provider="x") for i in items])
    titles = {k.title for k in keep}
    seen: set[str] = set()
    out = []
    for i in items:
        if i["title"] in titles and i["title"] not in seen:
            seen.add(i["title"])
            out.append(i)
    return out


def _catalysts(events: dict, news: dict) -> list[dict]:
    out = [{"type": "EARNINGS", "date": x.get("report_date"), "source": "earnings_calendar"} for x in (events or {}).get("calendar", [])]
    out += [{"type": lbl, "date": n.get("published_at"), "headline": n.get("title"), "source": "news"} for n in (news or {}).get("items", [])
            for lbl in an.classify_event(n.get("title", ""))["labels"] if lbl not in ("UNCLASSIFIED",)]
    return out[:30]


def _invalidations(evidence: dict) -> list[dict]:
    return [{"condition": f"evidence contradicting: {e['title'] or e['evidence_id']}", "evidence_id": e["evidence_id"]}
            for e in (evidence or {}).get("evidence", []) if an.polarity(e["text"]) == "BEARISH"][:10]
