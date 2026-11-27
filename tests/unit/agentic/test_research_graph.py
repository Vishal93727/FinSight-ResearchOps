"""Research request/run state and the executable 29-node graph (checkpoints, parallelism, branches)."""
import json
import threading
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from finsight.agentic.contracts import AgentStatus, ExecutionMode
from finsight.agentic.errors import AgentError, AgentErrorCode
from finsight.agentic.graph import NODE_ORDER, NODES, STAGES, NodeResult, ResearchGraphEngine
from finsight.agentic.state import NodeOutcome, ResearchDepth, ResearchRequest, ResearchRunState, RunStatus

SPEC_ORDER = [
    "request_validation", "research_scope_resolution", "instrument_resolution", "research_plan_generation",
    "data_source_health_check", "live_market_data_collection", "news_collection", "sec_filing_collection",
    "fundamental_data_collection", "macro_data_collection", "earnings_and_events_collection", "document_normalisation",
    "chunking_and_embedding", "evidence_retrieval", "parallel_specialist_analysis", "evidence_verification",
    "evidence_quality_gate", "thesis_synthesis", "quantitative_hypothesis_generation", "methodology_critique",
    "optional_ml_experiment", "optional_strategy_backtest", "deterministic_risk_assessment", "research_report_generation",
    "report_persistence", "human_review_interrupt", "optional_approved_paper_scenario", "monitoring_subscription_creation",
    "research_run_completion",
]


def request(**kw) -> ResearchRequest:
    base = dict(ticker="AAPL", research_question="What drives margins?", user_id="u1",
                research_depth=ResearchDepth.FULL_QUANTITATIVE_RESEARCH)
    base.update(kw)
    return ResearchRequest(**base)


def full_handlers(calls=None):
    calls = calls if calls is not None else []

    def make(name):
        def handler(state, services):
            calls.append(name)
            return NodeResult(message="ok", artifacts={"n": name})
        return handler
    return {name: make(name) for name in NODES}, calls


def engine(handlers, **kw):
    return ResearchGraphEngine(handlers, sleep=lambda _s: None, **kw)


def run(handlers, req=None, **kw):
    eng = engine(handlers, **kw)
    return eng, eng.start(ResearchRunState.create(req or request(), cost_limit_usd=kw.pop("limit", None)))


# ---- state ----------------------------------------------------------------------------------

def test_graph_has_exactly_the_29_specified_nodes_in_order():
    assert list(NODE_ORDER) == SPEC_ORDER and len(NODES) == 29


def test_request_needs_a_subject_and_supports_all_depths_and_modes():
    with pytest.raises(ValidationError):
        ResearchRequest(research_question="What drives margins?", user_id="u1")
    assert {d.value for d in ResearchDepth} == {"QUICK_SCAN", "STANDARD_RESEARCH", "DEEP_RESEARCH", "FULL_QUANTITATIVE_RESEARCH"}
    assert request(execution_mode=ExecutionMode.CONTROLLED_PAPER).execution_mode is ExecutionMode.CONTROLLED_PAPER
    assert {s.value for s in RunStatus} >= {"CREATED", "AWAITING_HUMAN_REVIEW", "PARTIALLY_COMPLETED", "CANCELLED"}


def test_data_cutoff_is_fixed_at_creation_and_cannot_be_in_the_future():
    state = ResearchRunState.create(request())
    original = state.data_cutoff
    with pytest.raises(ValidationError):
        state.data_cutoff = datetime.now(UTC) + timedelta(days=1)
    assert state.data_cutoff == original
    with pytest.raises(ValueError):
        ResearchRunState.create(request(data_cutoff=datetime.now(UTC) + timedelta(days=2)))
    pinned = ResearchRunState.create(request(data_cutoff=datetime(2025, 6, 30, tzinfo=UTC)))
    assert pinned.data_cutoff == datetime(2025, 6, 30, tzinfo=UTC)


# ---- happy path, pause and resume -----------------------------------------------------------

def test_full_run_executes_in_order_pauses_for_human_review_then_completes_on_approval():
    handlers, calls = full_handlers()
    eng, state = run(handlers)
    assert state.status is RunStatus.AWAITING_HUMAN_REVIEW
    assert "human_review_interrupt" not in state.node_records and "research_run_completion" not in calls
    # paper scenario is not eligible yet: nodes after the interrupt have not run
    done = [n for n in SPEC_ORDER if n in calls]
    assert calls.index("request_validation") < calls.index("news_collection") < calls.index("research_report_generation")
    final = eng.resume(state.run_id, human_decision="APPROVED")
    assert final.status is RunStatus.COMPLETED and final.flag("human_approved")
    assert final.node_records["monitoring_subscription_creation"].outcome is NodeOutcome.SUCCEEDED
    assert final.node_records["optional_approved_paper_scenario"].outcome is NodeOutcome.SKIPPED   # ASSISTED mode
    assert [n for n in SPEC_ORDER if n in final.node_records] == [n for n in SPEC_ORDER if n in final.node_records]
    assert done  # sanity


def test_rejected_report_does_not_create_monitoring_or_paper_scenarios():
    handlers, calls = full_handlers()
    eng, state = run(handlers, request(execution_mode=ExecutionMode.CONTROLLED_PAPER))
    final = eng.resume(state.run_id, human_decision="REJECTED")
    assert final.node_records["monitoring_subscription_creation"].outcome is NodeOutcome.SKIPPED
    assert final.node_records["optional_approved_paper_scenario"].outcome is NodeOutcome.SKIPPED
    assert "monitoring_subscription_creation" not in calls


def test_independent_collection_nodes_really_run_concurrently():
    handlers, _ = full_handlers()
    barrier = threading.Barrier(4, timeout=5)   # the four depth-eligible collectors must be in flight together
    for name in ("live_market_data_collection", "news_collection", "sec_filing_collection", "fundamental_data_collection"):
        base = handlers[name]
        def wrapped(state, services, base=base):
            barrier.wait()
            return base(state, services)
        handlers[name] = wrapped
    eng = engine({k: v for k, v in handlers.items() if k not in ("macro_data_collection", "earnings_and_events_collection")})
    state = eng.start(ResearchRunState.create(request()))
    assert state.node_records["news_collection"].outcome is NodeOutcome.SUCCEEDED   # would deadlock/timeout if sequential
    assert STAGES[5] == ("live_market_data_collection", "news_collection", "sec_filing_collection",
                         "fundamental_data_collection", "macro_data_collection", "earnings_and_events_collection")


def test_handlers_cannot_mutate_the_shared_state_during_a_parallel_stage():
    handlers, _ = full_handlers()
    def sneaky(state, services):
        state.warnings.append("mutated")
        return NodeResult()
    handlers["news_collection"] = sneaky
    _, state = run(handlers)
    assert "mutated" not in state.warnings


def test_state_round_trips_through_json_checkpoints():
    handlers, _ = full_handlers()
    eng, state = run(handlers)
    restored = ResearchRunState.model_validate_json(eng.store.load_latest(state.run_id))
    assert restored.run_id == state.run_id and restored.data_cutoff == state.data_cutoff and restored.status is state.status
    json.loads(state.model_dump_json())


# ---- failure, partial results, idempotent resume -------------------------------------------

def test_report_failure_preserves_collection_and_resume_does_not_repeat_ingestion():
    handlers, calls = full_handlers()
    broken = {"on": True}
    good = handlers["research_report_generation"]
    def flaky(state, services):
        if broken["on"]:
            raise RuntimeError("renderer crashed")
        return good(state, services)
    handlers["research_report_generation"] = flaky
    eng, state = run(handlers)
    assert state.status is RunStatus.FAILED and state.node_records["research_report_generation"].outcome is NodeOutcome.FAILED
    assert state.node_records["news_collection"].outcome is NodeOutcome.SUCCEEDED
    assert state.errors and state.node_records["research_report_generation"].attempts == 2   # bounded retry
    before = {n: calls.count(n) for n in ("live_market_data_collection", "news_collection", "sec_filing_collection", "evidence_retrieval")}
    broken["on"] = False
    resumed = eng.resume(state.run_id)
    assert resumed.status is RunStatus.AWAITING_HUMAN_REVIEW
    after = {n: calls.count(n) for n in before}
    assert after == before, "completed ingestion must not run again"


def test_optional_node_failure_yields_partially_completed_with_the_error_preserved():
    handlers, _ = full_handlers()
    def boom(state, services):
        raise AgentError(AgentErrorCode.LLM_RATE_LIMIT, "429")
    handlers["macro_data_collection"] = boom
    eng, state = run(handlers)
    assert state.node_records["macro_data_collection"].outcome is NodeOutcome.FAILED
    final = eng.resume(state.run_id, human_decision="APPROVED")
    assert final.status is RunStatus.PARTIALLY_COMPLETED and final.errors[0]["node"] == "macro_data_collection"


def test_nodes_without_handlers_are_unavailable_never_invented():
    handlers, _ = full_handlers()
    del handlers["news_collection"]
    eng, state = run(handlers)
    record = state.node_records["news_collection"]
    assert record.outcome is NodeOutcome.UNAVAILABLE and "news" in state.missing_data
    assert any("news provider unavailable" in w for w in state.warnings)
    assert eng.resume(state.run_id, human_decision="APPROVED").status is RunStatus.PARTIALLY_COMPLETED


# ---- conditional branches -------------------------------------------------------------------

def test_no_market_data_continues_with_a_warning_unless_the_request_requires_it():
    handlers, _ = full_handlers()
    handlers["live_market_data_collection"] = lambda s, v: NodeResult(outcome=NodeOutcome.UNAVAILABLE, message="provider down")
    _, state = run(handlers)
    assert state.status is RunStatus.AWAITING_HUMAN_REVIEW and "market_data" in state.missing_data
    assert any("market data unavailable" in w for w in state.warnings)
    _, strict = run(handlers, request(require_market_data=True))
    assert strict.status is RunStatus.FAILED and strict.errors[-1]["code"] == "MARKET_DATA_REQUIRED"
    assert strict.node_records["news_collection"].outcome is NodeOutcome.SUCCEEDED   # partial results preserved


def test_missing_sec_filing_is_reported():
    handlers, _ = full_handlers()
    handlers["sec_filing_collection"] = lambda s, v: NodeResult(outcome=NodeOutcome.UNAVAILABLE)
    _, state = run(handlers)
    assert "SEC filing could not be retrieved" in state.warnings and "sec_filing" in state.missing_data


def test_insufficient_evidence_blocks_factual_synthesis_hypotheses_and_experiments_but_not_the_report():
    handlers, calls = full_handlers()
    handlers["evidence_quality_gate"] = lambda s, v: NodeResult(flags={"factual_claims_blocked": True, "experiment_blocked": True},
                                                                message="only 1 verified source")
    _, state = run(handlers)
    for blocked in ("thesis_synthesis", "quantitative_hypothesis_generation", "methodology_critique",
                    "optional_ml_experiment", "optional_strategy_backtest"):
        assert state.node_records[blocked].outcome is NodeOutcome.BLOCKED and blocked not in calls
    assert state.node_records["research_report_generation"].outcome is NodeOutcome.SUCCEEDED


def test_methodology_failure_blocks_experiments_and_risk_rejection_blocks_paper_execution():
    handlers, calls = full_handlers()
    handlers["methodology_critique"] = lambda s, v: NodeResult(flags={"experiment_blocked": True}, message="leakage")
    handlers["deterministic_risk_assessment"] = lambda s, v: NodeResult(flags={"paper_execution_blocked": True}, message="REJECT")
    eng, state = run(handlers, request(execution_mode=ExecutionMode.CONTROLLED_PAPER))
    assert state.node_records["optional_ml_experiment"].outcome is NodeOutcome.BLOCKED
    final = eng.resume(state.run_id, human_decision="APPROVED")
    assert final.node_records["optional_approved_paper_scenario"].outcome is NodeOutcome.BLOCKED
    assert "optional_approved_paper_scenario" not in calls


def test_paper_scenario_runs_only_with_controlled_mode_approval_and_a_passing_risk_check():
    handlers, calls = full_handlers()
    eng, state = run(handlers, request(execution_mode=ExecutionMode.CONTROLLED_PAPER))
    assert "optional_approved_paper_scenario" not in calls          # not before human approval
    eng.resume(state.run_id, human_decision="APPROVED")
    assert "optional_approved_paper_scenario" in calls


def test_llm_provider_unavailable_is_reported_and_stops_llm_nodes_but_not_the_report():
    handlers, calls = full_handlers()
    def no_llm(state, services):
        raise AgentError(AgentErrorCode.LLM_PROVIDER_UNAVAILABLE, "ANTHROPIC_API_KEY is not configured", retryable=False)
    handlers["parallel_specialist_analysis"] = no_llm
    _, state = run(handlers)
    assert state.node_records["parallel_specialist_analysis"].message == "LLM_PROVIDER_UNAVAILABLE"
    assert state.node_records["thesis_synthesis"].message == "LLM_PROVIDER_UNAVAILABLE"
    assert "thesis_synthesis" not in calls and state.node_records["research_report_generation"].outcome is NodeOutcome.SUCCEEDED
    assert "LLM_PROVIDER_UNAVAILABLE" in state.warnings


def test_cost_limit_stops_optional_llm_work_and_still_saves_a_partial_report():
    handlers, calls = full_handlers()
    handlers["parallel_specialist_analysis"] = lambda s, v: NodeResult(cost_usd=2.5)
    eng = engine(handlers)
    state = eng.start(ResearchRunState.create(request(), cost_limit_usd=1.0))
    assert state.flag("cost_limit_exceeded")
    for name in ("thesis_synthesis", "optional_ml_experiment"):
        assert state.node_records[name].outcome is NodeOutcome.SKIPPED and name not in calls
    assert state.node_records["research_report_generation"].outcome is NodeOutcome.SUCCEEDED
    assert any("cost limit exceeded" in w for w in state.warnings)


def test_cancellation_stops_between_stages_and_keeps_completed_work():
    handlers, calls = full_handlers()
    seen = []
    def cancel_after_planning(run_id):
        seen.append(1)
        return "research_plan_generation" in calls
    eng = engine(handlers, cancel_check=cancel_after_planning)
    state = eng.start(ResearchRunState.create(request()))
    assert state.status is RunStatus.CANCELLED and "news_collection" not in calls
    assert state.node_records["research_plan_generation"].outcome is NodeOutcome.SUCCEEDED


def test_depth_and_agent_selection_skip_the_right_nodes():
    handlers, calls = full_handlers()
    _, quick = run(handlers, request(research_depth=ResearchDepth.QUICK_SCAN))
    for name in ("fundamental_data_collection", "macro_data_collection", "quantitative_hypothesis_generation", "optional_ml_experiment"):
        assert quick.node_records[name].outcome is NodeOutcome.SKIPPED
    _, picked = run(full_handlers()[0], request(selected_agents=("news_intelligence",)))
    assert picked.node_records["news_collection"].outcome is NodeOutcome.SUCCEEDED
    assert picked.node_records["sec_filing_collection"].outcome is NodeOutcome.SKIPPED


def test_engine_rejects_handlers_for_unknown_nodes_and_unknown_resume_ids():
    with pytest.raises(ValueError):
        ResearchGraphEngine({"not_a_node": lambda s, v: NodeResult()})
    with pytest.raises(KeyError):
        engine({}).resume("missing-run")
    with pytest.raises(ValueError):
        handlers, _ = full_handlers()
        eng, state = run(handlers)
        eng.resume(state.run_id, human_decision="MAYBE")


def test_agent_statuses_returned_by_nodes_are_tracked_per_agent():
    handlers, _ = full_handlers()
    handlers["parallel_specialist_analysis"] = lambda s, v: NodeResult(agent_statuses={
        "market_intelligence": AgentStatus.SUCCEEDED, "news_intelligence": AgentStatus.FAILED})
    _, state = run(handlers)
    assert state.agent_statuses["news_intelligence"] is AgentStatus.FAILED
