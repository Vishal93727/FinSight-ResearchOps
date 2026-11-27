"""Executable 29-node research graph (Part 25) with checkpoints, parallel stages and conditional branches.

The engine owns control flow, persistence and safety gates; node handlers own the work. A node
with no handler reports UNAVAILABLE ("not configured") and adds a warning, so the run is never
padded with invented data. Checkpoints are written after every stage, and ``resume`` skips every
node that already completed, so a failure late in the run never repeats data ingestion.
"""
from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

from finsight.agentic.contracts import AgentStatus, ExecutionMode
from finsight.agentic.errors import AgentError, AgentErrorCode
from finsight.agentic.state import NodeOutcome, NodeRecord, ResearchDepth, ResearchRunState, RunStatus

Services = Mapping[str, Any]


@dataclass
class NodeResult:
    outcome: NodeOutcome = NodeOutcome.SUCCEEDED
    message: str = ""
    artifacts: dict[str, Any] = field(default_factory=dict)
    flags: dict[str, bool] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    missing_data: list[str] = field(default_factory=list)
    agent_statuses: dict[str, AgentStatus] = field(default_factory=dict)
    cost_usd: float = 0.0


Handler = Callable[[ResearchRunState, Services], NodeResult]


@dataclass(frozen=True)
class NodeSpec:
    name: str
    status: RunStatus
    required: bool = True               # failure of a required node fails the run
    uses_llm: bool = False
    agent: str | None = None            # collection node -> the agent that must be selected
    min_depth: ResearchDepth = ResearchDepth.QUICK_SCAN
    blocked_by: str | None = None       # flag name that blocks the node
    needs_flag: str | None = None       # node runs only when this flag is true (e.g. approval)
    is_collection: bool = False
    is_experiment: bool = False


D = ResearchDepth
S = RunStatus
NODES: dict[str, NodeSpec] = {n.name: n for n in (
    NodeSpec("request_validation", S.VALIDATING),
    NodeSpec("research_scope_resolution", S.PLANNING),
    NodeSpec("instrument_resolution", S.PLANNING),
    NodeSpec("research_plan_generation", S.PLANNING),
    NodeSpec("data_source_health_check", S.COLLECTING_DATA, required=False),
    NodeSpec("live_market_data_collection", S.COLLECTING_DATA, required=False, agent="market_intelligence", is_collection=True),
    NodeSpec("news_collection", S.COLLECTING_DATA, required=False, agent="news_intelligence", is_collection=True),
    NodeSpec("sec_filing_collection", S.COLLECTING_DATA, required=False, agent="sec_filing", is_collection=True),
    NodeSpec("fundamental_data_collection", S.COLLECTING_DATA, required=False, agent="fundamental_analysis",
             min_depth=D.STANDARD_RESEARCH, is_collection=True),
    NodeSpec("macro_data_collection", S.COLLECTING_DATA, required=False, agent="macro_intelligence",
             min_depth=D.DEEP_RESEARCH, is_collection=True),
    NodeSpec("earnings_and_events_collection", S.COLLECTING_DATA, required=False, agent="earnings_events",
             min_depth=D.STANDARD_RESEARCH, is_collection=True),
    NodeSpec("document_normalisation", S.COLLECTING_DATA, required=False),
    NodeSpec("chunking_and_embedding", S.ANALYSING, required=False),
    NodeSpec("evidence_retrieval", S.ANALYSING, required=False),
    NodeSpec("parallel_specialist_analysis", S.ANALYSING, required=False, uses_llm=True),
    NodeSpec("evidence_verification", S.VERIFYING_EVIDENCE, required=False),
    NodeSpec("evidence_quality_gate", S.VERIFYING_EVIDENCE),
    NodeSpec("thesis_synthesis", S.ANALYSING, required=False, uses_llm=True, blocked_by="factual_claims_blocked"),
    NodeSpec("quantitative_hypothesis_generation", S.GENERATING_HYPOTHESES, required=False, uses_llm=True,
             min_depth=D.DEEP_RESEARCH, blocked_by="factual_claims_blocked"),
    NodeSpec("methodology_critique", S.GENERATING_HYPOTHESES, required=False, min_depth=D.DEEP_RESEARCH,
             blocked_by="factual_claims_blocked"),
    NodeSpec("optional_ml_experiment", S.RUNNING_EXPERIMENTS, required=False, uses_llm=True,
             min_depth=D.FULL_QUANTITATIVE_RESEARCH, blocked_by="experiment_blocked", is_experiment=True),
    NodeSpec("optional_strategy_backtest", S.RUNNING_EXPERIMENTS, required=False, uses_llm=True,
             min_depth=D.FULL_QUANTITATIVE_RESEARCH, blocked_by="experiment_blocked", is_experiment=True),
    NodeSpec("deterministic_risk_assessment", S.RISK_REVIEW, required=False),
    NodeSpec("research_report_generation", S.GENERATING_REPORT),
    NodeSpec("report_persistence", S.GENERATING_REPORT),
    NodeSpec("human_review_interrupt", S.AWAITING_HUMAN_REVIEW),
    NodeSpec("optional_approved_paper_scenario", S.RISK_REVIEW, required=False, blocked_by="paper_execution_blocked",
             needs_flag="human_approved"),
    NodeSpec("monitoring_subscription_creation", S.COMPLETED, required=False, needs_flag="human_approved"),
    NodeSpec("research_run_completion", S.COMPLETED),
)}

# Execution order. A tuple is a stage whose nodes have no data dependency on each other and run in parallel.
STAGES: tuple[tuple[str, ...], ...] = (
    ("request_validation",), ("research_scope_resolution",), ("instrument_resolution",), ("research_plan_generation",),
    ("data_source_health_check",),
    ("live_market_data_collection", "news_collection", "sec_filing_collection", "fundamental_data_collection",
     "macro_data_collection", "earnings_and_events_collection"),
    ("document_normalisation",), ("chunking_and_embedding",), ("evidence_retrieval",), ("parallel_specialist_analysis",),
    ("evidence_verification",), ("evidence_quality_gate",), ("thesis_synthesis",),
    ("quantitative_hypothesis_generation",), ("methodology_critique",),
    ("optional_ml_experiment", "optional_strategy_backtest"),   # independent of each other
    ("deterministic_risk_assessment",), ("research_report_generation",), ("report_persistence",),
    ("human_review_interrupt",), ("optional_approved_paper_scenario",), ("monitoring_subscription_creation",),
    ("research_run_completion",),
)
NODE_ORDER: tuple[str, ...] = tuple(n for stage in STAGES for n in stage)

_DEPTH_RANK = {D.QUICK_SCAN: 0, D.STANDARD_RESEARCH: 1, D.DEEP_RESEARCH: 2, D.FULL_QUANTITATIVE_RESEARCH: 3}


class CheckpointStore(Protocol):
    def save(self, run_id: str, after_nodes: tuple[str, ...], state_json: str) -> None: ...
    def load_latest(self, run_id: str) -> str | None: ...


class InMemoryCheckpointStore:
    def __init__(self) -> None:
        self.history: list[tuple[str, tuple[str, ...], str]] = []

    def save(self, run_id: str, after_nodes: tuple[str, ...], state_json: str) -> None:
        self.history.append((run_id, after_nodes, state_json))

    def load_latest(self, run_id: str) -> str | None:
        for rid, _, blob in reversed(self.history):
            if rid == run_id:
                return blob
        return None


class ResearchGraphEngine:
    def __init__(self, handlers: Mapping[str, Handler], services: Services | None = None, *,
                 store: CheckpointStore | None = None, cancel_check: Callable[[str], bool] | None = None,
                 max_node_attempts: int = 2, retry_delay: float = 0.0,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        unknown = set(handlers) - set(NODES)
        if unknown:
            raise ValueError(f"handlers for unknown nodes: {sorted(unknown)}")
        self._handlers = dict(handlers)
        self._services = services or {}
        self._store = store or InMemoryCheckpointStore()
        self._cancel = cancel_check or (lambda _run_id: False)
        self._attempts = max(1, max_node_attempts)
        self._delay = retry_delay
        self._sleep = sleep

    # -- public -------------------------------------------------------------------------------
    @property
    def store(self) -> CheckpointStore:
        return self._store

    def start(self, state: ResearchRunState) -> ResearchRunState:
        return self._drive(state)

    def resume(self, run_id: str, *, human_decision: str | None = None) -> ResearchRunState:
        blob = self._store.load_latest(run_id)
        if blob is None:
            raise KeyError(f"no checkpoint for run {run_id}")
        state = ResearchRunState.model_validate_json(blob)
        if state.status in (RunStatus.COMPLETED, RunStatus.PARTIALLY_COMPLETED, RunStatus.CANCELLED):
            return state
        if human_decision is not None:
            if human_decision not in ("APPROVED", "REJECTED"):
                raise ValueError("human_decision must be APPROVED or REJECTED")
            state.artifacts["human_review"] = {"decision": human_decision, "at": datetime.now(UTC).isoformat()}
        return self._drive(state)

    # -- control flow -------------------------------------------------------------------------
    def _checkpoint(self, state: ResearchRunState, after: tuple[str, ...]) -> None:
        self._store.save(state.run_id, after, state.model_dump_json())

    def _drive(self, state: ResearchRunState) -> ResearchRunState:
        for stage in STAGES:
            if self._cancel(state.run_id):
                state.status = RunStatus.CANCELLED
                state.warnings.append("run cancelled by user; completed stages were preserved")
                self._checkpoint(state, ())
                return state
            pending = tuple(n for n in stage if not state.done(n))
            if not pending:
                continue
            if "human_review_interrupt" in pending:
                decision = (state.artifacts.get("human_review") or {}).get("decision")
                if decision is None:
                    state.status = RunStatus.AWAITING_HUMAN_REVIEW
                    self._checkpoint(state, ())
                    return state
                state.flags["human_approved"] = decision == "APPROVED"
                self._record(state, "human_review_interrupt", NodeResult(message=f"human decision: {decision}"), 1)
                self._checkpoint(state, pending)
                continue
            state.status = NODES[pending[0]].status
            results = self._run_stage(state, pending)
            failed_required = None
            for name in pending:  # merge in stable order
                result, attempts = results[name]
                self._record(state, name, result, attempts)
                if result.outcome is NodeOutcome.FAILED and NODES[name].required:
                    failed_required = name
            self._apply_cost_limit(state)
            self._checkpoint(state, pending)
            if failed_required:
                state.status = RunStatus.FAILED
                self._checkpoint(state, ())
                return state
            if state.flag("market_data_required_missing"):
                state.status = RunStatus.FAILED
                state.errors.append({"node": "live_market_data_collection", "code": "MARKET_DATA_REQUIRED",
                                     "message": "market data was required but unavailable"})
                self._checkpoint(state, ())
                return state
        degraded = any(r.outcome in (NodeOutcome.FAILED, NodeOutcome.UNAVAILABLE) for r in state.node_records.values())
        state.status = RunStatus.PARTIALLY_COMPLETED if degraded else RunStatus.COMPLETED
        self._checkpoint(state, ("final",))
        return state

    def _run_stage(self, state: ResearchRunState, names: tuple[str, ...]) -> dict[str, tuple[NodeResult, int]]:
        snapshot = state.model_copy(deep=True)   # handlers read a snapshot; only the engine mutates state
        if len(names) == 1:
            return {names[0]: self._run_node(snapshot, names[0])}
        with ThreadPoolExecutor(max_workers=len(names), thread_name_prefix="node") as pool:
            futures = {name: pool.submit(self._run_node, snapshot, name) for name in names}
            return {name: future.result() for name, future in futures.items()}

    def _skip_reason(self, state: ResearchRunState, spec: NodeSpec) -> tuple[NodeOutcome, str] | None:
        req = state.request
        if spec.agent and req.selected_agents and spec.agent not in req.selected_agents:
            return NodeOutcome.SKIPPED, f"agent {spec.agent} not selected"
        if _DEPTH_RANK[req.research_depth] < _DEPTH_RANK[spec.min_depth]:
            return NodeOutcome.SKIPPED, f"not part of {req.research_depth.value}"
        if spec.needs_flag and not state.flag(spec.needs_flag):
            return NodeOutcome.SKIPPED, f"requires {spec.needs_flag}"
        if spec.name == "optional_approved_paper_scenario" and req.execution_mode is not ExecutionMode.CONTROLLED_PAPER:
            return NodeOutcome.SKIPPED, "paper mode not selected"
        if spec.blocked_by and state.flag(spec.blocked_by):
            reason = {"factual_claims_blocked": "insufficient verified evidence: factual claims are blocked",
                      "experiment_blocked": "methodology critique failed: experiment submission is blocked",
                      "paper_execution_blocked": "risk assessment rejected: paper execution is blocked"}.get(spec.blocked_by, spec.blocked_by)
            return NodeOutcome.BLOCKED, reason
        if spec.uses_llm and spec.name != "research_report_generation":
            if state.flag("llm_unavailable"):
                return NodeOutcome.UNAVAILABLE, AgentErrorCode.LLM_PROVIDER_UNAVAILABLE.value
            if state.flag("cost_limit_exceeded"):
                return NodeOutcome.SKIPPED, "cost limit exceeded: optional LLM work stopped"
        return None

    def _run_node(self, snapshot: ResearchRunState, name: str) -> tuple[NodeResult, int]:
        spec = NODES[name]
        skip = self._skip_reason(snapshot, spec)
        if skip is not None:
            outcome, message = skip
            return NodeResult(outcome=outcome, message=message), 0
        handler = self._handlers.get(name)
        if handler is None:
            return (NodeResult(outcome=NodeOutcome.UNAVAILABLE, message="capability not configured",
                               warnings=[f"{name}: capability not configured; no data was substituted"]), 0)
        last: Exception | None = None
        for attempt in range(1, self._attempts + 1):
            try:
                return handler(snapshot, self._services), attempt
            except AgentError as exc:
                last = exc
                if exc.code is AgentErrorCode.LLM_PROVIDER_UNAVAILABLE:
                    return (NodeResult(outcome=NodeOutcome.UNAVAILABLE, message=exc.code.value, flags={"llm_unavailable": True},
                                       warnings=[exc.code.value]), attempt)
                if not exc.retryable:
                    break
            except Exception as exc:  # noqa: BLE001 - handler bugs must not kill the run
                last = exc
            if attempt < self._attempts:
                self._sleep(self._delay)
        code = last.code.value if isinstance(last, AgentError) else type(last).__name__
        return (NodeResult(outcome=NodeOutcome.FAILED, message=f"{code}: {last}",
                           warnings=[f"{name} failed after {self._attempts} attempt(s)"]), self._attempts)

    def _record(self, state: ResearchRunState, name: str, result: NodeResult, attempts: int) -> None:
        now = datetime.now(UTC)
        state.node_records[name] = NodeRecord(name=name, outcome=result.outcome, message=result.message,
                                              attempts=attempts, started_at=now, finished_at=now)
        if result.artifacts:
            state.artifacts[name] = result.artifacts
        state.flags.update(result.flags)
        for text in result.warnings:
            if text not in state.warnings:
                state.warnings.append(text)
        for item in result.missing_data:
            if item not in state.missing_data:
                state.missing_data.append(item)
        state.agent_statuses.update(result.agent_statuses)
        state.cost_usd = round(state.cost_usd + result.cost_usd, 6)
        if result.outcome is NodeOutcome.FAILED:
            state.errors.append({"node": name, "code": result.message.split(":")[0], "message": result.message})
        if name == "live_market_data_collection" and result.outcome in (NodeOutcome.UNAVAILABLE, NodeOutcome.FAILED):
            note = "market data unavailable: prices and technical context are missing from this research"
            if note not in state.warnings:
                state.warnings.append(note)
            if "market_data" not in state.missing_data:
                state.missing_data.append("market_data")
            if state.request.require_market_data:
                state.flags["market_data_required_missing"] = True
        if name == "news_collection" and result.outcome in (NodeOutcome.UNAVAILABLE, NodeOutcome.FAILED):
            note = "news provider unavailable: no news was collected or inferred"
            if note not in state.warnings:
                state.warnings.append(note)
            if "news" not in state.missing_data:
                state.missing_data.append("news")
        if name == "sec_filing_collection" and result.outcome in (NodeOutcome.UNAVAILABLE, NodeOutcome.FAILED):
            note = "SEC filing could not be retrieved"
            if note not in state.warnings:
                state.warnings.append(note)
            if "sec_filing" not in state.missing_data:
                state.missing_data.append("sec_filing")

    def _apply_cost_limit(self, state: ResearchRunState) -> None:
        if state.cost_limit_usd is not None and state.cost_usd > state.cost_limit_usd and not state.flag("cost_limit_exceeded"):
            state.flags["cost_limit_exceeded"] = True
            state.warnings.append("cost limit exceeded: optional LLM calls stopped; a partial report will be saved")
