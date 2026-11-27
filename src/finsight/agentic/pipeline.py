"""Assembles providers, tools, agents and the graph engine from settings. No network or DB access at import time."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from finsight.agentic.autonomy import AutonomyLevel
from finsight.agentic.catalog import build_default_agents
from finsight.agentic.execution import AgentExecutionService, AuditSink
from finsight.agentic.graph import CheckpointStore, ResearchGraphEngine
from finsight.agentic.handlers_pipeline import (InMemoryEvidenceStore, MonitoringStore, PipelineConfig, ReportStore, make_handlers,
                                                InMemoryMonitoringStore, InMemoryReportStore)
from finsight.agentic.llm import AnthropicMessagesProvider, LLMProvider, ModelPrice
from finsight.agentic.providers.earnings import AlphaVantageEarnings, PolygonCorporateActions
from finsight.agentic.providers.fred import FredClient
from finsight.agentic.providers.http import HttpTransport, RateLimiter, UrllibTransport
from finsight.agentic.providers.market import AlphaVantageProvider, FallbackMarketData, MarketDataProvider, PolygonProvider
from finsight.agentic.providers.news import AlphaVantageNews, FallbackNews, GdeltNews, NewsProvider
from finsight.agentic.providers.sec import SecEdgarClient
from finsight.agentic.providers.http import ProviderError
from finsight.agentic.toolimpl import PlatformGateway, ToolDeps, build_registry


@dataclass
class Pipeline:
    engine: ResearchGraphEngine
    config: PipelineConfig
    deps: ToolDeps

    @property
    def capabilities(self) -> dict[str, bool]:
        d = self.deps
        return {"market_data": d.market is not None, "news": d.news is not None, "sec_edgar": d.sec is not None, "fred": d.fred is not None,
                "earnings": d.earnings is not None, "corporate_actions": d.actions is not None, "llm": self.config.executor is not None,
                "platform": d.platform is not None}


def build_deps(settings: Any, transport: HttpTransport | None = None, *, platform: PlatformGateway | None = None, rate_limits: bool = True) -> ToolDeps:
    t = transport or UrllibTransport()
    av_key, poly_key = getattr(settings, "alphavantage_api_key", None), getattr(settings, "polygon_api_key", None)
    av_limiter = RateLimiter(1 / 12) if rate_limits else None   # free Alpha Vantage tier is ~5 calls/minute
    market_ps: list[MarketDataProvider] = []
    for name in getattr(settings, "agentic_market_providers", ["alpha_vantage", "polygon"]):
        if name == "alpha_vantage" and av_key:
            market_ps.append(AlphaVantageProvider(av_key, t, limiter=av_limiter))
        elif name == "polygon" and poly_key:
            market_ps.append(PolygonProvider(poly_key, t, limiter=RateLimiter(1 / 12) if rate_limits else None))
    news_ps: list[NewsProvider] = []
    for name in getattr(settings, "agentic_news_providers", ["alpha_vantage", "gdelt"]):
        if name == "alpha_vantage" and av_key:
            news_ps.append(AlphaVantageNews(av_key, t, limiter=av_limiter))
        elif name == "gdelt":
            news_ps.append(GdeltNews(t, limiter=RateLimiter(0.2) if rate_limits else None))
    ua = getattr(settings, "sec_edgar_user_agent", "")
    try:
        sec = SecEdgarClient(ua, t, limiter=None if rate_limits else RateLimiter(10_000))
    except ProviderError:
        sec = None                            # placeholder or missing contact details: SEC calls are refused, not attempted
    if sec is not None and "example.com" in ua:
        sec = None
    fred_key = getattr(settings, "fred_api_key", None)
    return ToolDeps(transport=t, user_agent=ua, market=FallbackMarketData(market_ps) if market_ps else None, news=FallbackNews(news_ps) if news_ps else None,
                    sec=sec, fred=FredClient(fred_key, t) if fred_key else None, earnings=AlphaVantageEarnings(av_key, t, limiter=av_limiter) if av_key else None,
                    actions=PolygonCorporateActions(poly_key, t) if poly_key else None, platform=platform)


def build_pipeline(settings: Any, *, transport: HttpTransport | None = None, platform: PlatformGateway | None = None, llm: LLMProvider | None = None,
                   audit: AuditSink | None = None, store: CheckpointStore | None = None, cancel_check: Callable[[str], bool] | None = None,
                   autonomy: AutonomyLevel | None = None, paper_permission: bool = False, evidence_store: InMemoryEvidenceStore | None = None,
                   report_store: ReportStore | None = None, monitoring: MonitoringStore | None = None, extra_services: dict | None = None, clock: Callable[[], Any] | None = None, rate_limits: bool = True) -> Pipeline:
    deps = build_deps(settings, transport, platform=platform, rate_limits=rate_limits)
    if clock is not None:
        deps.clock = clock
    evidence = evidence_store or InMemoryEvidenceStore()
    deps.evidence = evidence
    registry_holder: dict[str, Any] = {}
    deps.artifacts = _ArtifactsView(registry_holder)
    registry = build_registry(deps)

    enabled = set(getattr(settings, "agentic_enabled_agents", []) or [])
    agents = build_default_agents(model_name=getattr(settings, "agentic_llm_model", "claude-sonnet-4-5"))
    if "*" in enabled:
        enabled = set(agents)
    agents = {k: (v.model_copy(update={"enabled_status": True}) if k in enabled else v) for k, v in agents.items()}

    provider = llm or AnthropicMessagesProvider(getattr(settings, "anthropic_api_key", None))
    configured = getattr(provider, "configured", True)
    price = None
    pi, po = getattr(settings, "agentic_price_input_per_mtok", None), getattr(settings, "agentic_price_output_per_mtok", None)
    if pi is not None and po is not None:
        price = ModelPrice(pi, po)
    executor = AgentExecutionService(registry, provider, audit=audit, price=price) if configured and enabled else None

    deps_available = {"llm_provider"} if executor else set()
    deps_available |= {k for k, v in {"market_data_provider": deps.market, "news_provider": deps.news, "sec_edgar": deps.sec, "fred": deps.fred,
                                       "earnings_provider": deps.earnings, "financial_statements_provider": deps.sec, "evidence_store": evidence,
                                       "verified_findings_store": evidence, "report_store": True}.items() if v}
    if platform is not None:
        deps_available |= {"feature_store", "ml_runtime", "backtest_engine", "risk_engine", "governance_store", "paper_broker", "outcome_store"}
    cfg = PipelineConfig(deps=deps, registry=registry, agents=agents, executor=executor, evidence_store=evidence,
                         report_store=report_store or InMemoryReportStore(), monitoring=monitoring or InMemoryMonitoringStore(),
                         autonomy=autonomy or AutonomyLevel(getattr(settings, "agentic_default_autonomy", 1)), paper_permission=paper_permission,
                         available_dependencies=frozenset(deps_available), min_evidence_items=getattr(settings, "agentic_min_evidence_items", 2),
                         min_evidence_sources=getattr(settings, "agentic_min_evidence_sources", 1),
                         **({"clock": clock} if clock else {}))
    engine = ResearchGraphEngine(make_handlers(cfg), extra_services or {}, store=store, cancel_check=cancel_check)
    registry_holder["engine"] = engine
    return Pipeline(engine=engine, config=cfg, deps=deps)


class _ArtifactsView:
    """Lets tools read artifacts of the latest checkpoint of a run (used by thesis tools)."""
    def __init__(self, holder: dict[str, Any]) -> None:
        self.holder = holder

    def state(self, run_id: str):
        from finsight.agentic.state import ResearchRunState
        engine = self.holder.get("engine")
        blob = engine.store.load_latest(run_id) if engine else None
        return ResearchRunState.model_validate_json(blob) if blob else None

    def get(self, run_id: str, node: str) -> dict:
        engine = self.holder.get("engine")
        blob = engine.store.load_latest(run_id) if engine else None
        if not blob:
            return {}
        import json
        return (json.loads(blob).get("artifacts") or {}).get(node) or {}
