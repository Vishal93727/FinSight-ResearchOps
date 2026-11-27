"""Agent definition, input, context and output contracts (Part 24.1 / 24.2).

An agent is a registered, versioned, tool-restricted component. Its output is a validated
structured object in which every factual claim names its own evidence, and interpretations
can never be presented as verified fact.
"""
from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class AgentStatus(StrEnum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    PARTIAL = "PARTIAL"
    FAILED = "FAILED"
    SKIPPED = "SKIPPED"
    CANCELLED = "CANCELLED"


class ExecutionMode(StrEnum):
    ASSISTED = "ASSISTED"            # autonomy level 1
    SCHEDULED = "SCHEDULED"          # level 2
    CONTROLLED_PAPER = "CONTROLLED_PAPER"  # level 3


class RetryPolicy(BaseModel):
    model_config = ConfigDict(frozen=True)
    max_attempts: int = Field(default=2, ge=1, le=5)
    backoff_seconds: float = Field(default=1.0, ge=0, le=60)
    backoff_multiplier: float = Field(default=2.0, ge=1, le=5)


class AgentDefinition(BaseModel):
    """Everything needed to run an agent reproducibly. Frozen: changes require a new prompt version."""
    model_config = ConfigDict(frozen=True)

    agent_id: str = Field(pattern=r"^[a-z][a-z0-9_]{2,63}$")
    agent_name: str
    description: str
    responsibilities: tuple[str, ...]
    input_schema: str = "AgentInput"
    output_schema: str = "AgentOutput"
    system_prompt: str                      # resolved text of ``prompt_version`` (see prompts.py)
    prompt_version: str
    model_provider: str = "anthropic"
    model_name: str = "claude-sonnet-4-5"
    allowed_tools: frozenset[str]
    prohibited_actions: tuple[str, ...]
    maximum_tool_calls: int = Field(default=12, ge=0, le=100)
    maximum_iterations: int = Field(default=6, ge=1, le=30)
    timeout_seconds: float = Field(default=120.0, gt=0, le=1800)
    retry_policy: RetryPolicy = RetryPolicy()
    required_dependencies: frozenset[str] = frozenset()
    execution_mode: ExecutionMode = ExecutionMode.ASSISTED
    enabled_status: bool = False


class AgentContext(BaseModel):
    """Per-execution identity and limits. Carries no database handle and no secrets."""
    model_config = ConfigDict(frozen=True)

    research_run_id: str
    execution_id: str
    user_id: str
    data_cutoff: datetime
    user_roles: frozenset[str] = frozenset()
    cost_limit_usd: float | None = Field(default=None, ge=0)
    can_create_financial_transactions: bool = False   # always False for LLM agents
    available_dependencies: frozenset[str] = frozenset()


class EvidenceItem(BaseModel):
    """A piece of untrusted evidence handed to an agent."""
    model_config = ConfigDict(frozen=True)
    evidence_id: str
    source_id: str
    text: str
    title: str | None = None
    content_sha256: str | None = None


class AgentInput(BaseModel):
    model_config = ConfigDict(frozen=True)
    task: str = Field(min_length=3, max_length=4000)
    evidence: tuple[EvidenceItem, ...] = ()
    parameters: dict[str, Any] = Field(default_factory=dict)


class FactualClaim(BaseModel):
    model_config = ConfigDict(frozen=True)
    claim: str = Field(min_length=3)
    evidence_ids: tuple[str, ...]
    source_ids: tuple[str, ...] = ()
    quote: str | None = None

    @field_validator("evidence_ids")
    @classmethod
    def _needs_evidence(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if not value:
            raise ValueError("a factual claim must cite at least one evidence id")
        return value


class Interpretation(BaseModel):
    """An opinion, inference or judgement. It is never a verified fact."""
    model_config = ConfigDict(frozen=True)
    statement: str = Field(min_length=3)
    basis_evidence_ids: tuple[str, ...] = ()
    confidence: str = Field(default="unspecified", pattern=r"^(low|medium|high|unspecified)$")
    verified: bool = False

    @model_validator(mode="after")
    def _never_verified(self) -> "Interpretation":
        if self.verified:
            raise ValueError("an interpretation cannot be marked verified")
        return self


class Calculation(BaseModel):
    model_config = ConfigDict(frozen=True)
    name: str
    value: float | int | str | None
    inputs: dict[str, Any] = Field(default_factory=dict)
    method: str | None = None


class Conflict(BaseModel):
    model_config = ConfigDict(frozen=True)
    description: str
    evidence_ids: tuple[str, ...] = ()


class TokenUsage(BaseModel):
    model_config = ConfigDict(frozen=True)
    input_tokens: int = 0
    output_tokens: int = 0

    def plus(self, other: "TokenUsage") -> "TokenUsage":
        return TokenUsage(input_tokens=self.input_tokens + other.input_tokens,
                          output_tokens=self.output_tokens + other.output_tokens)


class ModelMetadata(BaseModel):
    model_config = ConfigDict(frozen=True)
    provider: str
    model_name: str
    prompt_version: str
    output_schema_version: str = "1"


class AgentOutput(BaseModel):
    """Validated structured result of one agent execution (Part 24.2)."""
    model_config = ConfigDict(frozen=True)

    research_run_id: str
    agent_id: str
    execution_id: str
    status: AgentStatus
    executive_summary: str
    findings: tuple[str, ...] = ()
    factual_claims: tuple[FactualClaim, ...] = ()
    analytical_interpretations: tuple[Interpretation, ...] = ()
    evidence_ids: tuple[str, ...] = ()
    source_ids: tuple[str, ...] = ()
    calculations: tuple[Calculation, ...] = ()
    conflicts: tuple[Conflict, ...] = ()
    missing_information: tuple[str, ...] = ()
    limitations: tuple[str, ...] = ()
    follow_up_questions: tuple[str, ...] = ()
    model_metadata: ModelMetadata
    token_usage: TokenUsage = TokenUsage()
    execution_cost: float | None = None       # USD; None = price unknown, never guessed
    execution_duration: float = 0.0           # seconds


class ToolCallRecord(BaseModel):
    model_config = ConfigDict(frozen=True)
    execution_id: str
    agent_id: str
    tool: str
    arguments: dict[str, Any]
    ok: bool
    error_code: str | None = None
    duration_seconds: float = 0.0
    called_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    result_summary: str | None = None


class ExecutionRecord(BaseModel):
    """Audit trail for one agent execution. Contains no private reasoning text."""
    model_config = ConfigDict(frozen=True)
    execution_id: str
    research_run_id: str
    agent_id: str
    prompt_version: str
    status: AgentStatus
    attempts: int
    iterations: int
    tool_calls: tuple[ToolCallRecord, ...] = ()
    error_code: str | None = None
    error_message: str | None = None
    token_usage: TokenUsage = TokenUsage()
    execution_cost: float | None = None
    duration_seconds: float = 0.0
    started_at: datetime
    finished_at: datetime
    injection_findings: tuple[str, ...] = ()
