"""Canonical research request and run state (Part 26). The data cutoff is fixed at creation."""
from __future__ import annotations

import uuid
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from finsight.agentic.contracts import AgentStatus, ExecutionMode


class ResearchDepth(StrEnum):
    QUICK_SCAN = "QUICK_SCAN"
    STANDARD_RESEARCH = "STANDARD_RESEARCH"
    DEEP_RESEARCH = "DEEP_RESEARCH"
    FULL_QUANTITATIVE_RESEARCH = "FULL_QUANTITATIVE_RESEARCH"


class RunStatus(StrEnum):
    CREATED = "CREATED"
    VALIDATING = "VALIDATING"
    PLANNING = "PLANNING"
    COLLECTING_DATA = "COLLECTING_DATA"
    ANALYSING = "ANALYSING"
    VERIFYING_EVIDENCE = "VERIFYING_EVIDENCE"
    GENERATING_HYPOTHESES = "GENERATING_HYPOTHESES"
    RUNNING_EXPERIMENTS = "RUNNING_EXPERIMENTS"
    RISK_REVIEW = "RISK_REVIEW"
    GENERATING_REPORT = "GENERATING_REPORT"
    AWAITING_HUMAN_REVIEW = "AWAITING_HUMAN_REVIEW"
    PARTIALLY_COMPLETED = "PARTIALLY_COMPLETED"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


TERMINAL = frozenset({RunStatus.COMPLETED, RunStatus.PARTIALLY_COMPLETED, RunStatus.FAILED, RunStatus.CANCELLED})


class NodeOutcome(StrEnum):
    SUCCEEDED = "SUCCEEDED"
    SKIPPED = "SKIPPED"          # not needed for this run (depth, selection, flags)
    UNAVAILABLE = "UNAVAILABLE"  # capability or provider not available; nothing was invented
    BLOCKED = "BLOCKED"          # a safety gate stopped it
    FAILED = "FAILED"


class ResearchRequest(BaseModel):
    model_config = ConfigDict(frozen=True)
    ticker: str | None = Field(default=None, max_length=16)
    company_name: str | None = None
    cik: str | None = Field(default=None, pattern=r"^\d{1,10}$")
    watchlist_id: str | None = None
    research_question: str = Field(min_length=3, max_length=2000)
    research_depth: ResearchDepth = ResearchDepth.STANDARD_RESEARCH
    requested_sections: tuple[str, ...] = ()
    selected_agents: tuple[str, ...] = ()           # empty = all agents the depth requires
    time_horizon: str | None = None
    data_cutoff: datetime | None = None
    benchmark: str | None = None
    execution_mode: ExecutionMode = ExecutionMode.ASSISTED
    priority: int = Field(default=5, ge=0, le=9)
    user_id: str
    require_market_data: bool = False               # if True, missing market data fails the run

    @model_validator(mode="after")
    def _has_subject(self) -> "ResearchRequest":
        if not (self.ticker or self.company_name or self.cik or self.watchlist_id):
            raise ValueError("provide a ticker, company name, CIK or watchlist")
        return self


class NodeRecord(BaseModel):
    name: str
    outcome: NodeOutcome
    message: str = ""
    attempts: int = 0
    started_at: datetime
    finished_at: datetime


class ResearchRunState(BaseModel):
    run_id: str = Field(default_factory=lambda: str(uuid.uuid4()), frozen=True)
    request: ResearchRequest = Field(frozen=True)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC), frozen=True)
    data_cutoff: datetime = Field(frozen=True)       # immutable: later data never alters this run
    status: RunStatus = RunStatus.CREATED
    node_records: dict[str, NodeRecord] = Field(default_factory=dict)
    artifacts: dict[str, Any] = Field(default_factory=dict)
    agent_statuses: dict[str, AgentStatus] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
    missing_data: list[str] = Field(default_factory=list)
    errors: list[dict[str, str]] = Field(default_factory=list)
    flags: dict[str, bool] = Field(default_factory=dict)
    cost_usd: float = 0.0
    cost_limit_usd: float | None = None

    @classmethod
    def create(cls, request: ResearchRequest, *, cost_limit_usd: float | None = None, run_id: str | None = None) -> "ResearchRunState":
        cutoff = request.data_cutoff or datetime.now(UTC)
        if cutoff.tzinfo is None:
            cutoff = cutoff.replace(tzinfo=UTC)
        if cutoff > datetime.now(UTC):
            raise ValueError("data_cutoff cannot be in the future")
        kwargs: dict[str, Any] = {"request": request, "data_cutoff": cutoff, "cost_limit_usd": cost_limit_usd}
        if run_id:
            kwargs["run_id"] = run_id
        return cls(**kwargs)

    def flag(self, name: str) -> bool:
        return bool(self.flags.get(name, False))

    def done(self, node: str) -> bool:
        record = self.node_records.get(node)
        return record is not None and record.outcome is not NodeOutcome.FAILED
