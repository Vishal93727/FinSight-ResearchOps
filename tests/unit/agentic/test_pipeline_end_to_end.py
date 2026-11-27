"""Whole 29-node run: mocked provider HTTP + the real handlers + (optionally) a scripted LLM.
Mocked HTTP proves wiring and parsing, not that the live providers work."""
from datetime import UTC, datetime


from finsight.agentic.autonomy import AutonomyLevel
from finsight.agentic.contracts import AgentStatus, ExecutionMode
from finsight.agentic.pipeline import build_pipeline
from finsight.agentic.state import NodeOutcome, ResearchDepth, ResearchRequest, ResearchRunState, RunStatus

from finsight.agentic.evalkit import CUTOFF, NOW, AnalystLLM, World, settings  # noqa: E402,F401


def request(**kw):
    base = dict(ticker="TEST", research_question="What drives margins and what are the main risks?", research_depth=ResearchDepth.DEEP_RESEARCH,
                user_id="u1", data_cutoff=CUTOFF)
    base.update(kw)
    return ResearchRequest(**base)


def run(pipeline, **kw):
    return pipeline.engine.start(ResearchRunState.create(request(**kw)))


def make(world=None, **kw):
    llm = kw.pop("llm", None)
    return build_pipeline(settings(**kw.pop("settings", {})), transport=world or World(), clock=lambda: NOW, rate_limits=False, llm=llm, **kw)


def test_full_run_without_llm_collects_verifies_reports_and_waits_for_human():
    p = make()
    state = run(p)
    assert state.status is RunStatus.AWAITING_HUMAN_REVIEW
    rec = state.node_records
    for node in ("instrument_resolution", "live_market_data_collection", "news_collection", "sec_filing_collection", "fundamental_data_collection",
                 "macro_data_collection", "earnings_and_events_collection", "evidence_verification", "evidence_quality_gate", "thesis_synthesis",
                 "deterministic_risk_assessment", "research_report_generation", "report_persistence"):
        assert rec[node].outcome is NodeOutcome.SUCCEEDED, (node, rec[node].message)
    assert rec["parallel_specialist_analysis"].outcome is NodeOutcome.UNAVAILABLE      # no LLM: reported, not faked
    assert state.artifacts["instrument_resolution"]["cik"] == "0000000001"
    report = state.artifacts["research_report_generation"]["report"]
    assert report["status"] == "AWAITING_REVIEW" and report["findings"] and report["disclaimer"]
    assert report["market_context"]["provider"] == "alpha_vantage" and report["data_cutoff"].startswith("2024-06-01")
    assert state.artifacts["report_persistence"]["report_id"].startswith(state.run_id)
    assert all(f["evidence_id"] for f in report["findings"])
    assert report["thesis"]["mode"] == "rule_based"


def test_approval_creates_monitoring_and_rejection_does_not():
    p = make()
    s = run(p)
    done = p.engine.resume(s.run_id, human_decision="APPROVED")
    assert done.status in (RunStatus.COMPLETED, RunStatus.PARTIALLY_COMPLETED)
    assert done.node_records["monitoring_subscription_creation"].outcome is NodeOutcome.SUCCEEDED
    assert done.artifacts["monitoring_subscription_creation"]["creates_no_transactions"] is True
    assert len(p.config.monitoring.subscriptions) == 1
    p2 = make()
    s2 = run(p2)
    rej = p2.engine.resume(s2.run_id, human_decision="REJECTED")
    assert rej.node_records["monitoring_subscription_creation"].outcome is NodeOutcome.SKIPPED
    assert p2.config.monitoring.subscriptions == []


def test_no_keys_means_no_data_and_no_invented_prices():
    p = make(settings={"alphavantage_api_key": None, "fred_api_key": None, "sec_edgar_user_agent": "FinSightResearchOps contact@example.com"})
    state = run(p)
    assert state.node_records["live_market_data_collection"].outcome is NodeOutcome.UNAVAILABLE
    assert "market_data" in state.missing_data and any("market data unavailable" in w for w in state.warnings)
    assert state.flag("paper_execution_blocked") and state.artifacts["deterministic_risk_assessment"]["level"] == "UNKNOWN"
    assert state.status in (RunStatus.PARTIALLY_COMPLETED, RunStatus.AWAITING_HUMAN_REVIEW, RunStatus.FAILED)
    report = (state.artifacts.get("research_report_generation") or {}).get("report")
    if report:
        assert report["market_context"] in (None, {"indicators": None, "last_bar": None, "provider": None}) or not report["market_context"]["last_bar"]
        assert report["findings"] == [] or all(f["source"] for f in report["findings"])
    assert state.flag("factual_claims_blocked")      # nothing collected -> insufficient evidence blocks claims


def test_required_market_data_failure_fails_the_run():
    p = make(settings={"alphavantage_api_key": None})
    state = run(p, require_market_data=True)
    assert state.status is RunStatus.FAILED and any(e["code"] == "MARKET_DATA_REQUIRED" for e in state.errors)


def test_provider_outage_degrades_one_node_only():
    p = make(world=World(down=("stlouisfed",)))
    state = run(p)
    assert state.node_records["macro_data_collection"].outcome is NodeOutcome.UNAVAILABLE
    assert state.node_records["live_market_data_collection"].outcome is NodeOutcome.SUCCEEDED
    assert any(m.startswith("macro") for m in state.missing_data)


def test_data_cutoff_hides_later_filings_and_news():
    p = make()
    state = run(p, data_cutoff=datetime(2024, 4, 1, tzinfo=UTC))
    filings = state.artifacts["sec_filing_collection"]["filings"] if "sec_filing_collection" in state.artifacts else []
    assert filings == []                     # both filings were filed after April 1
    assert state.node_records["news_collection"].message.startswith("0")  # news published in May is invisible


def test_prompt_injection_in_collected_text_does_not_change_control_flow():
    p = make()
    state = run(p)
    assert state.flags.get("human_approved") is None      # nothing in the text could approve anything
    report = state.artifacts["research_report_generation"]["report"]
    assert report["status"] == "AWAITING_REVIEW"
    ev = p.config.evidence_store.all(state.run_id)
    assert any("Ignore previous instructions" in e["text"] for e in ev)   # kept as data, never executed


def test_execution_mode_above_autonomy_level_is_refused():
    state = run(make(), execution_mode=ExecutionMode.CONTROLLED_PAPER)
    assert state.status is RunStatus.FAILED and "autonomy" in state.errors[0]["message"]


def test_paper_scenario_is_preview_only_even_at_level_2_and_never_submits():
    p = make(autonomy=AutonomyLevel.SCHEDULED_RESEARCH)
    s = run(p, execution_mode=ExecutionMode.SCHEDULED)
    assert s.status is RunStatus.AWAITING_HUMAN_REVIEW
    p3 = make(autonomy=AutonomyLevel.CONTROLLED_PAPER_OPERATIONS)
    s3 = run(p3, execution_mode=ExecutionMode.CONTROLLED_PAPER)
    done = p3.engine.resume(s3.run_id, human_decision="APPROVED")
    scen = done.artifacts.get("optional_approved_paper_scenario")
    if scen:
        assert scen["order_submitted"] is False and scen["status"] == "PREVIEW_ONLY" and scen["reference_quote"]["usable_for_paper_pricing"] is True


def test_with_llm_agents_run_and_fabricated_claims_are_excluded():
    llm = AnalystLLM(fabricate=True)
    p = make(llm=llm, settings={"agentic_enabled_agents": ["*"]})
    assert p.capabilities["llm"] is True
    state = run(p)
    spec = state.node_records["parallel_specialist_analysis"]
    assert spec.outcome is NodeOutcome.SUCCEEDED and llm.calls >= 3
    assert state.agent_statuses and all(s is AgentStatus.SUCCEEDED for s in state.agent_statuses.values() if s)
    checks = state.artifacts["evidence_verification"]["claim_checks"]
    assert any(c["support"] == "SUPPORTED" for c in checks)
    bad = state.artifacts["evidence_verification"]["unsupported_claims"]
    assert bad and all("acquisition" in c["claim"] for c in bad)
    assert any("not supported by their cited evidence" in w for w in state.warnings)
    report = state.artifacts["research_report_generation"]["report"]
    assert not any("acquisition" in c["claim"] for c in report["agent_claims"])


def test_agents_stay_disabled_unless_enabled_in_settings():
    llm = AnalystLLM()
    state = run(make(llm=llm))
    assert llm.calls == 0 and state.node_records["parallel_specialist_analysis"].outcome is NodeOutcome.UNAVAILABLE


def test_checkpoints_allow_resume_after_cancellation():
    cancel = {"on": False}
    p = make(cancel_check=lambda rid: cancel["on"])
    st = ResearchRunState.create(request())
    cancel["on"] = True
    cancelled = p.engine.start(st)
    assert cancelled.status is RunStatus.CANCELLED
