"""All 29 node handlers (Part 25), wired to providers, tools, agents and stores.

Design rules
- Collection nodes call providers directly (deterministic code, not an LLM). Whatever they fetch becomes a
  *document* with provenance, which then flows through chunking, retrieval, verification and the quality gate.
- LLM agents add analysis on top of verified evidence. With no LLM configured the pipeline still completes using
  clearly labelled rule-based analysis; the affected node is reported UNAVAILABLE rather than faked.
- Nothing here can submit an order, approve a hypothesis or change a limit. Paper scenarios stop at a PENDING proposal.
"""
from __future__ import annotations

import hashlib
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from finsight.agentic import analytics as an
from finsight.agentic.autonomy import DEFAULT_LEVEL, AutonomyLevel
from finsight.agentic.contracts import AgentContext, AgentDefinition, AgentInput, AgentStatus, EvidenceItem, ExecutionMode
from finsight.agentic.execution import AgentExecutionService
from finsight.agentic.graph import NODES, Handler, NodeResult, Services
from finsight.agentic.handlers_core import core_handlers
from finsight.agentic.pit import Bar, utc
from finsight.agentic.providers.http import ProviderError
from finsight.agentic.sources import classify_source
from finsight.agentic.state import NodeOutcome, ResearchRunState
from finsight.agentic.toolimpl import ToolDeps
from finsight.agentic.tools import ToolRegistry

DISCLAIMER = ("This is research output for human review. It is not investment advice, not a recommendation to trade, and it "
              "contains no price prediction. Any paper scenario is a simulation with no real orders.")
MACRO_SERIES = {"CPIAUCSL": "CPI (all urban consumers)", "UNRATE": "Unemployment rate", "FEDFUNDS": "Effective federal funds rate", "GDPC1": "Real GDP"}


# --------------------------------------------------------------------------- stores (in-memory defaults)
class ReportStore(Protocol):
    def save(self, run_id: str, report: dict) -> str: ...


class MonitoringStore(Protocol):
    def subscribe(self, run_id: str, user_id: str, subject: str, monitors: list[str]) -> str: ...


class InMemoryEvidenceStore:
    def __init__(self) -> None:
        self.rows: dict[str, dict[str, dict]] = {}

    def put(self, run_id: str, rows: list[dict]) -> None:
        self.rows[run_id] = {r["evidence_id"]: r for r in rows}

    def mark_verified(self, run_id: str, evidence_ids: list[str]) -> None:
        for eid in evidence_ids:
            if eid in self.rows.get(run_id, {}):
                self.rows[run_id][eid]["verified"] = True

    def get(self, run_id: str, evidence_id: str) -> dict | None:
        return self.rows.get(run_id, {}).get(evidence_id)

    def all(self, run_id: str) -> list[dict]:
        return list(self.rows.get(run_id, {}).values())


class InMemoryReportStore:
    def __init__(self) -> None:
        self.reports: dict[str, list[dict]] = {}

    def save(self, run_id: str, report: dict) -> str:
        versions = self.reports.setdefault(run_id, [])
        versions.append(report)
        return f"{run_id}:v{len(versions)}"


class InMemoryMonitoringStore:
    def __init__(self) -> None:
        self.subscriptions: list[dict] = []

    def subscribe(self, run_id: str, user_id: str, subject: str, monitors: list[str]) -> str:
        sid = str(uuid.uuid4())
        self.subscriptions.append({"id": sid, "run_id": run_id, "user_id": user_id, "subject": subject, "monitors": monitors})
        return sid


@dataclass
class PipelineConfig:
    deps: ToolDeps
    registry: ToolRegistry
    agents: dict[str, AgentDefinition] = field(default_factory=dict)
    executor: AgentExecutionService | None = None
    evidence_store: InMemoryEvidenceStore = field(default_factory=InMemoryEvidenceStore)
    report_store: ReportStore = field(default_factory=InMemoryReportStore)
    monitoring: MonitoringStore = field(default_factory=InMemoryMonitoringStore)
    autonomy: AutonomyLevel = DEFAULT_LEVEL
    paper_permission: bool = False                       # explicit human grant needed for Level 3 proposals
    available_dependencies: frozenset[str] = frozenset()
    min_evidence_items: int = 2
    min_evidence_sources: int = 1
    vol_high: float = 0.60
    drawdown_high: float = -0.50
    min_dollar_volume: float = 1_000_000.0
    macro_series: tuple[str, ...] = tuple(MACRO_SERIES)
    max_parallel_agents: int = 4
    clock: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))


# --------------------------------------------------------------------------- helpers
def _ctx(state: ResearchRunState, cfg: PipelineConfig, execution_id: str | None = None) -> AgentContext:
    return AgentContext(research_run_id=state.run_id, execution_id=execution_id or str(uuid.uuid4()), user_id=state.request.user_id,
                        data_cutoff=state.data_cutoff, cost_limit_usd=None, can_create_financial_transactions=False,
                        available_dependencies=cfg.available_dependencies)


def _tool(cfg: PipelineConfig, state: ResearchRunState, name: str, **kwargs: Any) -> Any:
    spec = cfg.registry.get(name)
    if spec is None or not spec.implemented:
        raise ProviderError("NOT_CONFIGURED", f"{name} is not available", provider=name)
    return spec.fn(_ctx(state, cfg), **kwargs)  # type: ignore[misc]


def _doc(kind: str, key: str, title: str, text: str, *, provider: str, url: str | None = None, published_at: str | None = None) -> dict:
    ident = hashlib.sha256(f"{kind}|{key}|{text}".encode()).hexdigest()[:16]
    tier = classify_source(url or provider).tier
    return {"id": f"{kind}-{ident}", "title": title, "filename": f"{kind}.txt", "text": text,
            "meta": {"kind": kind, "provider": provider, "url": url, "published_at": published_at, "source_tier": tier}}


def _unavailable(name: str, exc: Exception) -> NodeResult:
    code = exc.code if isinstance(exc, ProviderError) else type(exc).__name__
    return NodeResult(outcome=NodeOutcome.UNAVAILABLE, message=f"{name}: {code}", missing_data=[f"{name}:{code}"],
                      warnings=[f"{name} unavailable ({code}); nothing was substituted"])


def _subject(state: ResearchRunState) -> dict:
    return (state.artifacts.get("instrument_resolution") or {})


def _retrieved() -> str:
    return datetime.now(UTC).isoformat()


# --------------------------------------------------------------------------- planning nodes
def make_handlers(cfg: PipelineConfig) -> dict[str, Handler]:
    core = core_handlers()

    def request_validation(state: ResearchRunState, services: Services) -> NodeResult:
        req = state.request
        problems = []
        if state.data_cutoff > cfg.clock() + timedelta(minutes=1):
            problems.append("data cutoff is in the future")
        if req.execution_mode is not ExecutionMode.ASSISTED and cfg.autonomy < AutonomyLevel.SCHEDULED_RESEARCH:
            problems.append(f"execution mode {req.execution_mode.value} needs autonomy level 2 or higher (current {int(cfg.autonomy)})")
        if problems:
            return NodeResult(outcome=NodeOutcome.FAILED, message="; ".join(problems))
        return NodeResult(message="request valid", artifacts={"data_cutoff": state.data_cutoff.isoformat(), "autonomy_level": int(cfg.autonomy)})

    def research_scope_resolution(state: ResearchRunState, services: Services) -> NodeResult:
        req = state.request
        sections = list(req.requested_sections) or ["summary", "evidence", "market_context", "risks", "limitations"]
        return NodeResult(message=f"{req.research_depth.value} scope", artifacts={"depth": req.research_depth.value, "sections": sections, "question": req.research_question,
                                                                           "horizon": req.time_horizon, "benchmark": (req.benchmark or "SPY").upper()})

    def instrument_resolution(state: ResearchRunState, services: Services) -> NodeResult:
        req = state.request
        symbol = (req.ticker or "").upper() or None
        out: dict[str, Any] = {"symbol": symbol, "cik": req.cik, "name": req.company_name, "resolved_by": "request"}
        warnings: list[str] = []
        if symbol and not req.cik:
            try:
                out.update(_tool(cfg, state, "resolve_instrument", symbol=symbol))
                out["resolved_by"] = "sec_company_tickers"
            except (ProviderError, Exception) as exc:  # noqa: BLE001 - resolution failure degrades, never invents a CIK
                warnings.append(f"could not resolve {symbol} to an SEC CIK ({getattr(exc, 'code', type(exc).__name__)}); SEC-based collection will be skipped")
        if not symbol and not out.get("cik") and not out.get("name"):
            return NodeResult(outcome=NodeOutcome.FAILED, message="no resolvable subject")
        return NodeResult(message=f"{symbol or out.get('name')}", artifacts=out, warnings=warnings)

    def research_plan_generation(state: ResearchRunState, services: Services) -> NodeResult:
        req = state.request
        plan = []
        for name, spec in NODES.items():
            if spec.is_collection:
                from finsight.agentic.graph import _DEPTH_RANK
                if _DEPTH_RANK[req.research_depth] >= _DEPTH_RANK[spec.min_depth] and (not req.selected_agents or spec.agent in req.selected_agents):
                    plan.append({"node": name, "agent": spec.agent})
        return NodeResult(message=f"{len(plan)} collection steps", artifacts={"collection_steps": plan, "analysis": "specialist agents if an LLM is configured, otherwise rule-based",
                                                                              "verification": "content hash, lexical support, quality gate", "human_review": "required before any follow-on action"})

    def data_source_health_check(state: ResearchRunState, services: Services) -> NodeResult:
        d = cfg.deps
        status = {"market_data": d.market is not None, "news": d.news is not None, "sec_edgar": d.sec is not None, "fred": d.fred is not None,
                  "earnings": d.earnings is not None, "llm": cfg.executor is not None}
        missing = [k for k, v in status.items() if not v]
        return NodeResult(message="configuration check (not a live probe)", artifacts={"configured": status, "note": "use /api/v1/market-data/health for a live probe"},
                          warnings=[f"not configured: {', '.join(missing)}"] if missing else [])

    # ----------------------------------------------------------------------- collection nodes
    def live_market_data_collection(state: ResearchRunState, services: Services) -> NodeResult:
        sub = _subject(state)
        symbol = sub.get("symbol")
        if not symbol:
            return NodeResult(outcome=NodeOutcome.UNAVAILABLE, message="no ticker", missing_data=["market_data:no_ticker"])
        end = utc(state.data_cutoff).date()
        try:
            bars = _tool(cfg, state, "get_historical_bars", symbol=symbol, start=(end - timedelta(days=400)).isoformat(), end=end.isoformat())
            quote = None
            try:
                quote = _tool(cfg, state, "get_latest_quote", symbol=symbol)
            except Exception as exc:  # noqa: BLE001 - bars alone are still useful
                quote_note = f"latest quote unavailable ({getattr(exc, 'code', type(exc).__name__)})"
            else:
                quote_note = None
        except Exception as exc:  # noqa: BLE001
            return _unavailable("market_data", exc)
        rows = bars["bars"]
        if any(i["severity"] == "ERROR" for i in bars["quality_issues"]):
            return NodeResult(outcome=NodeOutcome.FAILED, message="market data failed quality checks: " + "; ".join(i["code"] for i in bars["quality_issues"] if i["severity"] == "ERROR"))
        if not rows:
            return NodeResult(outcome=NodeOutcome.UNAVAILABLE, message="provider returned no bars", missing_data=["market_data:empty"])
        ind = an.technical_indicators([Bar(timestamp=datetime.fromisoformat(r["date"]).replace(tzinfo=UTC), open=r["open"], high=r["high"], low=r["low"], close=r["close"],
                                           volume=r.get("volume")) for r in rows])
        last = rows[-1]
        text = (f"Market data for {symbol} from {bars['provider']} (daily bars), latest bar {last['date']}: close {last['close']}, volume {last['volume']}. "
                f"20-day return {_pct(ind['return_20d'])}, 20-day annualised volatility {_pct(ind['annualised_vol_20d'])}, RSI(14) {_num(ind['rsi_14'])}, "
                f"maximum drawdown over the window {_pct(ind['max_drawdown'])}. Descriptive statistics only; not a forecast.")
        docs = [_doc("market", f"{symbol}-{last['date']}", f"{symbol} market data", text, provider=bars["provider"], published_at=last["date"])]
        warnings = [i["message"] for i in bars["quality_issues"]][:5] + ([quote_note] if quote_note else [])
        return NodeResult(message=f"{len(rows)} bars to {last['date']}", warnings=warnings, artifacts={
            "provider": bars["provider"], "symbol": symbol, "last_bar": last, "indicators": ind, "quote": quote, "retrieved_at": _retrieved(),
            "closes": [[r["date"], r["close"], r.get("volume")] for r in rows[-260:]], "quality_issues": bars["quality_issues"], "documents": docs})

    def news_collection(state: ResearchRunState, services: Services) -> NodeResult:
        sub = _subject(state)
        query = sub.get("symbol") or sub.get("name") or state.request.company_name
        try:
            items = _tool(cfg, state, "search_financial_news", query=query, limit=20)
        except Exception as exc:  # noqa: BLE001
            return _unavailable("news", exc)
        docs = []
        for it in items[:15]:
            body = f"{it['title']}. {it.get('summary') or ''}".strip()
            docs.append(_doc("news", it["url"], it["title"][:120], f"{body} (source: {it['source']}, published {it['published_at'][:10]}, via {it['provider']})",
                             provider=it["provider"], url=it["url"], published_at=it["published_at"]))
        events = [{"title": i["title"], "labels": an.classify_event(i["title"])["labels"]} for i in items]
        return NodeResult(message=f"{len(items)} item(s)", artifacts={"items": items, "events": events, "retrieved_at": _retrieved(), "documents": docs,
                                                                       "note": "headline classification is keyword_rule_v1"})

    def sec_filing_collection(state: ResearchRunState, services: Services) -> NodeResult:
        cik = _subject(state).get("cik")
        if not cik:
            return NodeResult(outcome=NodeOutcome.UNAVAILABLE, message="no CIK", missing_data=["sec_filings:no_cik"])
        try:
            filings = _tool(cfg, state, "get_sec_submissions", cik=cik, forms=["10-K", "10-Q", "8-K"], limit=15)
        except Exception as exc:  # noqa: BLE001
            return _unavailable("sec_filings", exc)
        docs, warnings = [], []
        listing = "; ".join(f"{f['form']} filed {f['filing_date'][:10]} (accession {f['accession']})" for f in filings)
        docs.append(_doc("sec", f"{cik}-list", "SEC filing list", f"Recent SEC filings for CIK {cik}: {listing}.", provider="sec_edgar", url="https://www.sec.gov/", published_at=_retrieved()))
        main = next((f for f in filings if f["form"] in ("10-K", "10-Q")), None)
        if main:
            try:
                got = _tool(cfg, state, "download_sec_filing", cik=cik, accession=main["accession"])
                sections = _tool(cfg, state, "parse_filing_sections", text=got["text"])
                for key in ("ITEM_1A", "ITEM_7"):
                    if sections.get(key):
                        docs.append(_doc("sec", f"{main['accession']}-{key}", f"{main['form']} {key.replace('ITEM_', 'Item ')} ({main['filing_date'][:10]})",
                                         sections[key][:12_000], provider="sec_edgar", url=main["url"], published_at=main["filing_date"]))
                if len(docs) == 1:
                    warnings.append("filing text was downloaded but its Item sections could not be parsed")
            except Exception as exc:  # noqa: BLE001
                warnings.append(f"filing text unavailable ({getattr(exc, 'code', type(exc).__name__)})")
        return NodeResult(message=f"{len(filings)} filing(s)", warnings=warnings, artifacts={"filings": filings, "retrieved_at": _retrieved(), "documents": docs})

    def fundamental_data_collection(state: ResearchRunState, services: Services) -> NodeResult:
        sub = _subject(state)
        cik = sub.get("cik")
        if not cik:
            return NodeResult(outcome=NodeOutcome.UNAVAILABLE, message="no CIK", missing_data=["fundamentals:no_cik"])
        try:
            income = _tool(cfg, state, "get_income_statement", cik=cik)
            balance = _tool(cfg, state, "get_balance_sheet", cik=cik)
            cash = _tool(cfg, state, "get_cash_flow_statement", cik=cik)
        except Exception as exc:  # noqa: BLE001
            return _unavailable("fundamentals", exc)
        lines = []
        for part in (income, balance, cash):
            for label, series in part["facts"].items():
                for day in sorted(series)[-4:]:
                    lines.append(f"{label.replace('_', ' ')} for period ending {day}: {series[day]:,.2f}")
        if not lines:
            return NodeResult(outcome=NodeOutcome.UNAVAILABLE, message="no XBRL facts at the cutoff", missing_data=["fundamentals:empty"])
        growth = _tool(cfg, state, "calculate_growth_metrics", cik=cik)
        ratios = _tool(cfg, state, "get_financial_ratios", cik=cik, symbol=sub.get("symbol"))
        text = ("SEC XBRL fundamentals known by the data cutoff. " + ". ".join(lines) + ". "
                f"Revenue growth versus previous period {_pct(growth.get('latest_vs_previous_period'))}, year over year {_pct(growth.get('year_over_year'))}. "
                f"Net margin {_pct(ratios.get('net_margin'))}, operating margin {_pct(ratios.get('operating_margin'))}.")
        doc = _doc("fundamentals", cik, "SEC XBRL fundamentals", text[:12_000], provider="sec_xbrl", url="https://data.sec.gov/", published_at=_retrieved())
        return NodeResult(message=f"{len(lines)} fact(s)", artifacts={"income": income, "balance": balance, "cash_flow": cash, "growth": growth, "ratios": ratios,
                                                                       "retrieved_at": _retrieved(), "documents": [doc]})

    def macro_data_collection(state: ResearchRunState, services: Services) -> NodeResult:
        docs, series_out, warnings = [], {}, []
        for sid in cfg.macro_series:
            try:
                got = _tool(cfg, state, "get_fred_series", series_id=sid, start=(utc(state.data_cutoff).date() - timedelta(days=800)).isoformat())
            except Exception as exc:  # noqa: BLE001
                if not docs and sid == cfg.macro_series[0]:
                    return _unavailable("macro", exc)
                warnings.append(f"{sid}: {getattr(exc, 'code', type(exc).__name__)}")
                continue
            obs = got["observations"]
            if not obs:
                continue
            ch = _tool(cfg, state, "calculate_macro_changes", observations=[{"date": o["date"], "value": o["value"]} for o in obs])
            series_out[sid] = {"latest": ch, "vintage_as_of": got["as_of"]}
            docs.append(_doc("macro", sid, MACRO_SERIES.get(sid, sid), f"{MACRO_SERIES.get(sid, sid)} ({sid}) as known on {got['as_of']}: latest {ch.get('latest')} for {ch.get('latest_date')}, "
                                                                          f"year over year {_pct(ch.get('year_over_year_pct'))}.", provider="fred",
                             url=f"https://fred.stlouisfed.org/series/{sid}", published_at=got["as_of"]))
        if not docs:
            return NodeResult(outcome=NodeOutcome.UNAVAILABLE, message="no macro observations", missing_data=["macro:empty"], warnings=warnings)
        return NodeResult(message=f"{len(docs)} series", warnings=warnings, artifacts={"series": series_out, "retrieved_at": _retrieved(), "documents": docs})

    def earnings_and_events_collection(state: ResearchRunState, services: Services) -> NodeResult:
        sub = _subject(state)
        symbol, cik = sub.get("symbol"), sub.get("cik")
        calendar, releases, warnings, docs = [], [], [], []
        try:
            if symbol:
                calendar = _tool(cfg, state, "get_earnings_calendar", symbol=symbol)
        except Exception as exc:  # noqa: BLE001
            warnings.append(f"earnings calendar: {getattr(exc, 'code', type(exc).__name__)}")
        try:
            if cik:
                releases = _tool(cfg, state, "get_earnings_release", cik=cik, limit=3)
        except Exception as exc:  # noqa: BLE001
            warnings.append(f"earnings releases: {getattr(exc, 'code', type(exc).__name__)}")
        if not calendar and not releases:
            return NodeResult(outcome=NodeOutcome.UNAVAILABLE, message="no earnings data", missing_data=["earnings:empty"], warnings=warnings)
        if calendar:
            docs.append(_doc("earnings", f"{symbol}-cal", f"{symbol} earnings calendar", "Scheduled earnings: " + "; ".join(
                f"report date {c['report_date']} (estimate EPS {c['eps_estimate']})" for c in calendar[:4]) + ".", provider="alpha_vantage_earnings",
                url="https://www.alphavantage.co/", published_at=_retrieved()))
        if releases:
            docs.append(_doc("earnings", f"{cik}-8k", "Recent 8-K filings (earnings releases)", "Recent 8-K filings: " + "; ".join(
                f"filed {r['filing_date'][:10]} accession {r['accession']}" for r in releases) + ".", provider="sec_edgar", url=releases[0]["url"], published_at=releases[0]["filing_date"]))
        return NodeResult(message=f"{len(calendar)} scheduled, {len(releases)} releases", warnings=warnings,
                          artifacts={"calendar": calendar, "releases": releases, "retrieved_at": _retrieved(), "documents": docs})

    # ----------------------------------------------------------------------- evidence nodes
    def evidence_retrieval(state: ResearchRunState, services: Services) -> NodeResult:
        result = core["evidence_retrieval"](state, services)
        rows = result.artifacts.get("evidence") or []
        for r in rows:
            meta = r.get("meta") or {}
            r["url"], r["provider"], r["published_at"] = meta.get("url"), meta.get("provider"), meta.get("published_at")
            r["kind"], r["source_tier"] = meta.get("kind"), meta.get("source_tier")
        cfg.evidence_store.put(state.run_id, rows)
        return result

    def parallel_specialist_analysis(state: ResearchRunState, services: Services) -> NodeResult:
        if cfg.executor is None:
            return NodeResult(outcome=NodeOutcome.UNAVAILABLE, message="LLM provider not configured: specialist agents did not run",
                              warnings=["no LLM configured: specialist analysis is rule-based"], missing_data=["llm_analysis"])
        evidence = (state.artifacts.get("evidence_retrieval") or {}).get("evidence") or []
        if not evidence:
            return NodeResult(outcome=NodeOutcome.UNAVAILABLE, message="no evidence to analyse")
        domain = {"market_intelligence": "market", "news_intelligence": "news", "sec_filing": "sec", "fundamental_analysis": "fundamentals",
                  "macro_intelligence": "macro", "earnings_events": "earnings"}
        jobs = []
        for agent_id, kind in domain.items():
            definition = cfg.agents.get(agent_id)
            items = [e for e in evidence if e.get("kind") == kind][:8]
            if definition and definition.enabled_status and items:
                jobs.append((definition, items))
        if not jobs:
            return NodeResult(outcome=NodeOutcome.UNAVAILABLE, message="no enabled specialist agent has matching evidence", missing_data=["llm_analysis"])
        outputs, statuses, cost = {}, {}, 0.0

        def one(job: tuple[AgentDefinition, list[dict]]) -> tuple[str, Any, Any]:
            definition, items = job
            record, out = run_agent(cfg, state, definition.agent_id, f"Analyse the supplied evidence for {_subject(state).get('symbol') or 'the subject'} to help answer: {state.request.research_question}", items)
            return definition.agent_id, record, out

        with ThreadPoolExecutor(max_workers=cfg.max_parallel_agents) as pool:
            for agent_id, record, out in pool.map(one, jobs):
                statuses[agent_id] = record.status
                cost += record.execution_cost or 0.0
                outputs[agent_id] = out.model_dump(mode="json") if out else {"error": record.error_code, "message": record.error_message}
        ok = sum(1 for s in statuses.values() if s is AgentStatus.SUCCEEDED)
        return NodeResult(outcome=NodeOutcome.SUCCEEDED if ok else NodeOutcome.UNAVAILABLE, message=f"{ok}/{len(jobs)} agents completed",
                          artifacts={"agent_outputs": outputs}, agent_statuses=statuses, cost_usd=cost,
                          warnings=[f"agent {a} did not complete" for a, s in statuses.items() if s is not AgentStatus.SUCCEEDED])

    def evidence_verification(state: ResearchRunState, services: Services) -> NodeResult:
        result = core["evidence_verification"](state, services)
        by_id = {e["evidence_id"]: e for e in (state.artifacts.get("evidence_retrieval") or {}).get("evidence") or []}
        verified_ids = set(result.artifacts.get("verified_ids") or [])
        claims, unsupported = [], []
        for agent_id, out in ((state.artifacts.get("parallel_specialist_analysis") or {}).get("agent_outputs") or {}).items():
            for c in out.get("factual_claims") or []:
                best = {"verdict": "UNSUPPORTED", "overlap": 0.0}
                for eid in c.get("evidence_ids", []):
                    if eid in verified_ids and eid in by_id:
                        s = an.lexical_support(c["claim"], by_id[eid]["text"])
                        if s["overlap"] >= best["overlap"]:
                            best = s
                row = {"agent": agent_id, "claim": c["claim"], "evidence_ids": c["evidence_ids"], "support": best["verdict"], "overlap": best["overlap"],
                       "method": "lexical_overlap_v1 (not semantic entailment)"}
                claims.append(row)
                if best["verdict"] == "UNSUPPORTED":
                    unsupported.append(row)
        cfg.evidence_store.mark_verified(state.run_id, sorted(verified_ids))
        result.artifacts["claim_checks"] = claims
        result.artifacts["unsupported_claims"] = unsupported
        if unsupported:
            result.warnings.append(f"{len(unsupported)} agent claim(s) were not supported by their cited evidence and are excluded")
        return result

    # ----------------------------------------------------------------------- synthesis nodes
    def verified_evidence(state: ResearchRunState) -> list[dict]:
        ok = set((state.artifacts.get("evidence_verification") or {}).get("verified_ids") or [])
        return [e for e in (state.artifacts.get("evidence_retrieval") or {}).get("evidence") or [] if e["evidence_id"] in ok]

    def thesis_synthesis(state: ResearchRunState, services: Services) -> NodeResult:
        ev = verified_evidence(state)
        from finsight.agentic.toolimpl import _catalysts, _invalidations
        buckets = {"BULLISH": [], "BEARISH": [], "NEUTRAL": []}
        for e in ev:
            if e.get("source_tier", 9) <= 4 or e.get("kind") in ("market", "fundamentals", "macro"):
                buckets[an.polarity(e["text"]) if e.get("kind") in ("news", "sec", "earnings") else "NEUTRAL"].append(
                    {"evidence_id": e["evidence_id"], "excerpt": e["text"][:220], "source": e.get("provider"), "tier": e.get("source_tier")})
        out: dict[str, Any] = {"mode": "rule_based", "method": "polarity keyword rules over verified evidence (not a model-authored thesis)",
                               "bullish": buckets["BULLISH"], "bearish": buckets["BEARISH"], "neutral_context": buckets["NEUTRAL"],
                               "catalysts": _catalysts(state.artifacts.get("earnings_and_events_collection") or {}, state.artifacts.get("news_collection") or {}),
                               "invalidation_conditions": _invalidations(state.artifacts.get("evidence_retrieval") or {})}
        cost, statuses = 0.0, {}
        definition = cfg.agents.get("investment_thesis")
        if cfg.executor is not None and definition and definition.enabled_status and ev:
            record, agent_out = run_agent(cfg, state, "investment_thesis", f"Weigh the verified evidence for and against a thesis that helps answer: {state.request.research_question}", ev[:12])
            statuses["investment_thesis"] = record.status
            cost += record.execution_cost or 0.0
            if agent_out is not None:
                out.update({"mode": "agent", "agent_output": agent_out.model_dump(mode="json")})
        return NodeResult(message=f"{out['mode']} thesis: {len(out['bullish'])} bullish, {len(out['bearish'])} bearish", artifacts=out, agent_statuses=statuses, cost_usd=cost)

    def quantitative_hypothesis_generation(state: ResearchRunState, services: Services) -> NodeResult:
        symbol = _subject(state).get("symbol")
        if not symbol:
            return NodeResult(outcome=NodeOutcome.UNAVAILABLE, message="no ticker for a price-based hypothesis")
        bench = (state.request.benchmark or "SPY").upper()
        features = ["momentum_5d", "sma_ratio_20d", "volatility_20d"]
        ev = [{"evidence_id": e["evidence_id"], "excerpt": e["text"][:200]} for e in verified_evidence(state)[:6]]
        proposal = {"title": f"{symbol}: trailing momentum and volatility test", "symbol": symbol, "benchmark": bench, "features": features, "target": "target_next_day_return",
                    "evaluation": "walk_forward_out_of_sample", "evidence": ev,
                    "thesis": f"Test whether {', '.join(features)}, each known at the close of day t, predict the next-session return of {symbol} out of sample, net of costs, against {bench}.",
                    "rationale": "Template hypothesis built from descriptive context. It is a question to test, not a prediction, and needs human approval before any experiment."}
        return NodeResult(message="template hypothesis proposed", artifacts={"mode": "template", "proposal": proposal})

    def _experiment_node(kind: str) -> Handler:
        def handler(state: ResearchRunState, services: Services) -> NodeResult:
            proposal = (state.artifacts.get("quantitative_hypothesis_generation") or {}).get("proposal")
            spec = cfg.registry.get("create_experiment_proposal")
            if not proposal or spec is None or not spec.implemented:
                return NodeResult(outcome=NodeOutcome.UNAVAILABLE, message=f"{kind}: experiments run from Experiment Lab after human approval; no proposal service attached",
                                  warnings=[f"{kind} was not run"])
            res = spec.fn(_ctx(state, cfg), kind=kind, proposal=proposal)  # type: ignore[misc]
            return NodeResult(message=f"{kind} proposal created (pending human approval)", artifacts={"proposal_result": res, "status": "PENDING_APPROVAL"})
        return handler

    def deterministic_risk_assessment(state: ResearchRunState, services: Services) -> NodeResult:
        market = state.artifacts.get("live_market_data_collection") or {}
        closes = market.get("closes") or []
        if len(closes) < 30:
            return NodeResult(message="risk UNKNOWN: insufficient market data", flags={"paper_execution_blocked": True},
                              artifacts={"level": "UNKNOWN", "flags": ["no or too little market data"], "metrics": {}},
                              warnings=["risk could not be assessed without market data; paper execution is blocked"])
        px = [c[1] for c in closes]
        rets = [px[i] / px[i - 1] - 1 for i in range(1, len(px))]
        mu = sum(rets) / len(rets)
        vol = (sum((r - mu) ** 2 for r in rets) / (len(rets) - 1)) ** 0.5 * 252 ** 0.5
        dd = an.max_drawdown(px)
        dv = [c[1] * c[2] for c in closes[-20:] if c[2]]
        adv = sum(dv) / len(dv) if dv else None
        flags = []
        if vol > cfg.vol_high:
            flags.append(f"annualised volatility {vol:.0%} above {cfg.vol_high:.0%}")
        if dd < cfg.drawdown_high:
            flags.append(f"maximum drawdown {dd:.0%} worse than {cfg.drawdown_high:.0%}")
        if adv is not None and adv < cfg.min_dollar_volume:
            flags.append(f"average daily dollar volume ${adv:,.0f} below ${cfg.min_dollar_volume:,.0f}")
        if (state.artifacts.get("evidence_quality_gate") or {}).get("passed") is False:
            flags.append("evidence quality gate failed")
        level = "HIGH" if len(flags) >= 2 or any("volatility" in f or "drawdown" in f for f in flags) else "MEDIUM" if flags else "LOW"
        out = {"level": level, "flags": flags, "metrics": {"annualised_volatility": vol, "max_drawdown": dd, "avg_daily_dollar_volume": adv, "window_days": len(px)},
               "method": "deterministic thresholds from configuration"}
        return NodeResult(message=f"risk {level}", artifacts=out, flags={"paper_execution_blocked": True} if level == "HIGH" else {})

    # ----------------------------------------------------------------------- report nodes
    def research_report_generation(state: ResearchRunState, services: Services) -> NodeResult:
        report = build_report(state)
        return NodeResult(message=f"report with {len(report['findings'])} cited finding(s)", artifacts={"report": report})

    def report_persistence(state: ResearchRunState, services: Services) -> NodeResult:
        report = (state.artifacts.get("research_report_generation") or {}).get("report")
        if not report:
            return NodeResult(outcome=NodeOutcome.FAILED, message="no report to persist")
        rid = cfg.report_store.save(state.run_id, report)
        return NodeResult(message=f"saved {rid}", artifacts={"report_id": rid, "status": "AWAITING_REVIEW"})

    def optional_approved_paper_scenario(state: ResearchRunState, services: Services) -> NodeResult:
        if cfg.autonomy < AutonomyLevel.SCHEDULED_RESEARCH:
            return NodeResult(outcome=NodeOutcome.SKIPPED, message="autonomy level 1: no paper scenarios")
        symbol = _subject(state).get("symbol")
        try:
            quote = _tool(cfg, state, "get_validated_market_quote", symbol=symbol)
        except Exception as exc:  # noqa: BLE001 - never price a scenario with an unvalidated or invented quote
            return NodeResult(outcome=NodeOutcome.UNAVAILABLE, message=f"no validated quote: {getattr(exc, 'code', type(exc).__name__)}", missing_data=["paper_quote"],
                              warnings=["paper scenario not created: no validated market quote"])
        out: dict[str, Any] = {"symbol": symbol, "reference_quote": quote, "order_submitted": False,
                               "note": "preview only; submitting a paper order is a separate human action"}
        spec = cfg.registry.get("create_paper_order_proposal")
        account, notional = services.get("paper_account_id"), float(services.get("paper_notional", 0) or 0)
        if cfg.autonomy >= AutonomyLevel.CONTROLLED_PAPER_OPERATIONS and cfg.paper_permission and spec is not None and spec.implemented and account and notional > 0:
            qty = int(notional // quote["price"])
            if qty >= 1:
                out["proposal"] = spec.fn(_ctx(state, cfg), account_id=account, symbol=symbol, reference_price=quote["price"], quote_time=quote["as_of"], quantity=qty,  # type: ignore[misc]
                                          source_run_id=state.run_id)
                out["status"] = "PROPOSED_PENDING_HUMAN_APPROVAL"
            else:
                out["status"] = "PREVIEW_ONLY"
                out["note"] = "configured notional is smaller than one share"
        else:
            out["status"] = "PREVIEW_ONLY"
        return NodeResult(message=out["status"], artifacts=out)

    def monitoring_subscription_creation(state: ResearchRunState, services: Services) -> NodeResult:
        symbol = _subject(state).get("symbol") or _subject(state).get("name")
        monitors = ["price_and_volatility", "news", "sec_filings", "earnings_calendar", "evidence_staleness"]
        sid = cfg.monitoring.subscribe(state.run_id, state.request.user_id, str(symbol), monitors)
        return NodeResult(message=f"subscribed to {len(monitors)} monitors", artifacts={"subscription_id": sid, "monitors": monitors, "creates_no_transactions": True})

    def research_run_completion(state: ResearchRunState, services: Services) -> NodeResult:
        counts: dict[str, int] = {}
        for rec in state.node_records.values():
            counts[rec.outcome.value] = counts.get(rec.outcome.value, 0) + 1
        return NodeResult(message="run finished", artifacts={"node_outcomes": counts, "warnings": len(state.warnings), "missing_data": list(state.missing_data),
                                                              "report_id": (state.artifacts.get("report_persistence") or {}).get("report_id")})

    handlers: dict[str, Handler] = {
        **core, "request_validation": request_validation, "research_scope_resolution": research_scope_resolution, "instrument_resolution": instrument_resolution,
        "research_plan_generation": research_plan_generation, "data_source_health_check": data_source_health_check,
        "live_market_data_collection": live_market_data_collection, "news_collection": news_collection, "sec_filing_collection": sec_filing_collection,
        "fundamental_data_collection": fundamental_data_collection, "macro_data_collection": macro_data_collection,
        "earnings_and_events_collection": earnings_and_events_collection, "evidence_retrieval": evidence_retrieval,
        "parallel_specialist_analysis": parallel_specialist_analysis, "evidence_verification": evidence_verification, "thesis_synthesis": thesis_synthesis,
        "quantitative_hypothesis_generation": quantitative_hypothesis_generation, "optional_ml_experiment": _experiment_node("ml_experiment"),
        "optional_strategy_backtest": _experiment_node("strategy_backtest"), "deterministic_risk_assessment": deterministic_risk_assessment,
        "research_report_generation": research_report_generation, "report_persistence": report_persistence,
        "optional_approved_paper_scenario": optional_approved_paper_scenario, "monitoring_subscription_creation": monitoring_subscription_creation,
        "research_run_completion": research_run_completion,
    }
    # evidence quality gate thresholds come from config
    gate = core["evidence_quality_gate"]
    handlers["evidence_quality_gate"] = lambda s, svc: gate(s, {**svc, "min_evidence_items": svc.get("min_evidence_items", cfg.min_evidence_items),
                                                                  "min_evidence_sources": svc.get("min_evidence_sources", cfg.min_evidence_sources)})
    return handlers


# --------------------------------------------------------------------------- agents
def run_agent(cfg: PipelineConfig, state: ResearchRunState, agent_id: str, task: str, evidence: list[dict]):
    definition = cfg.agents[agent_id]
    items = tuple(EvidenceItem(evidence_id=e["evidence_id"], source_id=e["source_id"], text=e["text"], title=e.get("title"), content_sha256=e.get("text_sha256")) for e in evidence)
    context = AgentContext(research_run_id=state.run_id, execution_id=str(uuid.uuid4()), user_id=state.request.user_id, data_cutoff=state.data_cutoff,
                           cost_limit_usd=None, can_create_financial_transactions=False, available_dependencies=cfg.available_dependencies)
    assert cfg.executor is not None
    return cfg.executor.run(definition, AgentInput(task=task, evidence=items, parameters={"symbol": _subject(state).get("symbol")}), context)


# --------------------------------------------------------------------------- report
def _pct(v: float | None) -> str:
    return "n/a" if v is None else f"{v:.1%}"


def _num(v: float | None) -> str:
    return "n/a" if v is None else f"{v:.1f}"


def build_report(state: ResearchRunState) -> dict:
    a = state.artifacts
    sub = a.get("instrument_resolution") or {}
    gate = a.get("evidence_quality_gate") or {}
    blocked = state.flag("factual_claims_blocked")
    ok = set((a.get("evidence_verification") or {}).get("verified_ids") or [])
    evidence = [e for e in (a.get("evidence_retrieval") or {}).get("evidence") or [] if e["evidence_id"] in ok]
    findings = [{"evidence_id": e["evidence_id"], "statement": e["text"][:300], "source": e.get("provider") or e.get("title"), "url": e.get("url"),
                 "source_tier": e.get("source_tier"), "published_at": e.get("published_at")} for e in evidence] if not blocked else []
    provenance = []
    for node in ("live_market_data_collection", "news_collection", "sec_filing_collection", "fundamental_data_collection", "macro_data_collection", "earnings_and_events_collection"):
        rec = state.node_records.get(node)
        if rec:
            provenance.append({"node": node, "outcome": rec.outcome.value, "message": rec.message, "retrieved_at": (a.get(node) or {}).get("retrieved_at"),
                               "provider": (a.get(node) or {}).get("provider")})
    thesis = a.get("thesis_synthesis") or {}
    risk = a.get("deterministic_risk_assessment") or {}
    market = a.get("live_market_data_collection") or {}
    agent_claims = [c for c in (a.get("evidence_verification") or {}).get("claim_checks", []) if c["support"] != "UNSUPPORTED"]
    summary = (f"Research on {sub.get('symbol') or sub.get('name')} ({state.request.research_depth.value}) for the question: {state.request.research_question}. "
               + ("Evidence was insufficient, so no factual conclusions are drawn." if blocked else f"{len(findings)} verified evidence item(s) from {gate.get('sources', 0)} source(s) were used."))
    return {
        "run_id": state.run_id, "status": "AWAITING_REVIEW", "generated_at": datetime.now(UTC).isoformat(), "data_cutoff": state.data_cutoff.isoformat(),
        "subject": sub, "question": state.request.research_question, "depth": state.request.research_depth.value, "executive_summary": summary,
        "findings": findings, "agent_claims": agent_claims,
        "thesis": {k: thesis.get(k) for k in ("mode", "method", "bullish", "bearish", "catalysts", "invalidation_conditions")} if thesis and not blocked else None,
        "market_context": {"indicators": market.get("indicators"), "last_bar": market.get("last_bar"), "provider": market.get("provider")} if market else None,
        "risk": risk or None, "hypothesis": (a.get("quantitative_hypothesis_generation") or {}).get("proposal"),
        "methodology_critique": a.get("methodology_critique"), "provenance": provenance, "missing_data": list(state.missing_data), "warnings": list(state.warnings),
        "limitations": ["Lexical retrieval and keyword rules are used where noted; they are not semantic language-model judgements.",
                        "Provider data is as delivered by the provider and may be delayed or revised.", *[f"Missing: {m}" for m in state.missing_data]],
        "node_outcomes": {n: r.outcome.value for n, r in state.node_records.items()}, "disclaimer": DISCLAIMER,
    }
