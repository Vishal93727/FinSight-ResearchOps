"""Request/response models for the agentic API. Responses never include prompts, tool arguments with secrets, or reasoning text."""
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from finsight.agentic.contracts import ExecutionMode
from finsight.agentic.state import ResearchDepth


class RunCreate(BaseModel):
    ticker: str | None = Field(default=None, max_length=16, pattern=r"^[A-Za-z][A-Za-z0-9.\-]{0,15}$")
    company_name: str | None = Field(default=None, max_length=200)
    cik: str | None = Field(default=None, pattern=r"^\d{1,10}$")
    watchlist_id: str | None = None
    research_question: str = Field(min_length=3, max_length=2000)
    research_depth: ResearchDepth = ResearchDepth.STANDARD_RESEARCH
    requested_sections: list[str] = Field(default_factory=list, max_length=12)
    selected_agents: list[str] = Field(default_factory=list, max_length=16)
    time_horizon: str | None = Field(default=None, max_length=40)
    data_cutoff: datetime | None = None
    benchmark: str | None = Field(default=None, max_length=16)
    execution_mode: ExecutionMode = ExecutionMode.ASSISTED
    priority: int = Field(default=5, ge=0, le=9)
    require_market_data: bool = False
    cost_limit_usd: float | None = Field(default=None, ge=0, le=1000)
    idempotency_key: str | None = Field(default=None, min_length=8, max_length=128)


class DecisionCreate(BaseModel):
    decision: str = Field(pattern=r"^(APPROVED|REJECTED)$")
    comment: str = Field(default="", max_length=4000)


class AutonomyChange(BaseModel):
    level: int = Field(ge=1, le=3)
    reason: str = Field(min_length=5, max_length=1000)


class AgentToggle(BaseModel):
    enabled: bool


class WatchlistCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    symbols: list[str] = Field(min_length=1, max_length=50)


class ScheduleCreate(BaseModel):
    name: str = Field(min_length=3, max_length=120)
    kind: str
    interval_minutes: int = Field(ge=5, le=10080)
    enabled: bool = False
    config: dict = Field(default_factory=dict)


class SubscriptionCreate(BaseModel):
    symbol: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9.\-]{0,15}$")
    monitors: list[str] = Field(default_factory=lambda: ["price_and_volatility", "news", "sec_filings", "earnings_calendar", "evidence_staleness"])


class PaperProposalDecision(BaseModel):
    decision: str = Field(pattern=r"^(APPROVED|REJECTED)$")


class RunSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    status: str
    research_depth: str
    ticker: str | None
    research_question: str
    data_cutoff: datetime
    autonomy_level: int
    cost_usd: float
    report_id: str | None
    warnings: list
    missing_data: list
    created_at: datetime
    updated_at: datetime
    completed_at: datetime | None
