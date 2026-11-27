"""Application service for research runs. Depends only on small ports, so it is tested with in-memory fakes;
the SQL implementations live in ``repository.py`` and the HTTP/Celery layers are thin wrappers around this class."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol

from finsight.agentic.autonomy import AutonomyLevel
from finsight.agentic.pipeline import Pipeline
from finsight.agentic.state import TERMINAL, ResearchRequest, ResearchRunState, RunStatus

REVIEWER_ROLES = frozenset({"ADMIN", "RESEARCH_ANALYST", "QUANT_RESEARCHER", "RISK_REVIEWER", "MODEL_REVIEWER"})
MAX_WATCHLIST_FANOUT = 10


class ServiceError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status, self.message = status, message


class RunRepository(Protocol):
    def create(self, state: ResearchRunState, *, autonomy_level: int, idempotency_key: str | None, job_id: str | None) -> None: ...
    def find_by_idempotency(self, user_id: str, key: str) -> str | None: ...
    def owner(self, run_id: str) -> str | None: ...
    def status(self, run_id: str) -> RunStatus | None: ...
    def load_state(self, run_id: str) -> ResearchRunState | None: ...
    def sync(self, state: ResearchRunState) -> None: ...
    def request_cancel(self, run_id: str) -> None: ...
    def cancel_requested(self, run_id: str) -> bool: ...
    def add_decision(self, run_id: str, decision: str, comment: str, reviewer_id: str) -> None: ...
    def watchlist_symbols(self, user_id: str, watchlist_id: str) -> list[str] | None: ...
    def current_autonomy(self) -> AutonomyLevel: ...


PipelineFactory = Callable[[str, str], Pipeline]       # (run_id, user_id) -> Pipeline wired with DB stores


@dataclass
class Submitted:
    runs: list[ResearchRunState]
    created: bool


class AgenticService:
    def __init__(self, repo: RunRepository, factory: PipelineFactory, *, clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self.repo, self.factory, self.clock = repo, factory, clock

    # ---------------------------------------------------------------- submit
    def submit(self, *, user_id: str, request: ResearchRequest, idempotency_key: str | None = None, cost_limit_usd: float | None = None) -> Submitted:
        if idempotency_key:
            existing = self.repo.find_by_idempotency(user_id, idempotency_key)
            if existing:
                state = self.repo.load_state(existing)
                if state is not None:
                    return Submitted([state], created=False)
        level = self.repo.current_autonomy()
        requests = [request]
        if request.watchlist_id and not request.ticker:
            symbols = self.repo.watchlist_symbols(user_id, request.watchlist_id)
            if symbols is None:
                raise ServiceError(404, "watchlist not found")
            if not symbols:
                raise ServiceError(422, "watchlist is empty")
            requests = [request.model_copy(update={"ticker": s, "watchlist_id": None}) for s in symbols[:MAX_WATCHLIST_FANOUT]]
        runs = []
        for i, req in enumerate(requests):
            state = ResearchRunState.create(req.model_copy(update={"user_id": user_id}), cost_limit_usd=cost_limit_usd)
            self.repo.create(state, autonomy_level=int(level), idempotency_key=idempotency_key if i == 0 else None, job_id=None)
            runs.append(state)
        return Submitted(runs, created=True)

    # ---------------------------------------------------------------- execute (worker)
    def execute(self, run_id: str) -> dict:
        """Idempotent: safe if the queue delivers the same task twice or a worker died mid-run."""
        state = self.repo.load_state(run_id)
        if state is None:
            return {"status": "missing", "run_id": run_id}
        if state.status in TERMINAL or state.status is RunStatus.AWAITING_HUMAN_REVIEW:
            return {"status": state.status.value.lower(), "run_id": run_id, "noop": True}
        pipeline = self.factory(run_id, state.request.user_id)
        try:
            fresh = state.status is RunStatus.CREATED and not state.node_records
            result = pipeline.engine.start(state) if fresh else pipeline.engine.resume(run_id)
        except Exception as exc:  # noqa: BLE001 - the run must end in a recorded state, never vanish
            state.status = RunStatus.FAILED
            state.errors.append({"code": "UNEXPECTED_ERROR", "message": f"{type(exc).__name__}: {exc}"[:500]})
            self.repo.sync(state)
            raise
        self.repo.sync(result)
        return {"status": result.status.value.lower(), "run_id": run_id, "cost_usd": result.cost_usd}

    # ---------------------------------------------------------------- human review
    def decide(self, run_id: str, *, decision: str, comment: str, reviewer_id: str, reviewer_roles: frozenset[str]) -> ResearchRunState:
        if decision not in ("APPROVED", "REJECTED"):
            raise ServiceError(422, "decision must be APPROVED or REJECTED")
        if not (reviewer_roles & REVIEWER_ROLES):
            raise ServiceError(403, "your role cannot review research runs")
        state = self.repo.load_state(run_id)
        if state is None:
            raise ServiceError(404, "run not found")
        if state.status is not RunStatus.AWAITING_HUMAN_REVIEW:
            raise ServiceError(409, f"run is {state.status.value}; only runs awaiting review can be decided")
        if decision == "REJECTED" and not comment.strip():
            raise ServiceError(422, "a comment is required when rejecting")
        self.repo.add_decision(run_id, decision, comment.strip(), reviewer_id)
        pipeline = self.factory(run_id, state.request.user_id)
        result = pipeline.engine.resume(run_id, human_decision=decision)
        self.repo.sync(result)
        return result

    # ---------------------------------------------------------------- cancel
    def cancel(self, run_id: str, *, actor_id: str, actor_roles: frozenset[str]) -> RunStatus:
        owner, status = self.repo.owner(run_id), self.repo.status(run_id)
        if owner is None or status is None:
            raise ServiceError(404, "run not found")
        if owner != actor_id and "ADMIN" not in actor_roles:
            raise ServiceError(403, "you cannot cancel another user's run")
        if status in TERMINAL:
            raise ServiceError(409, f"run is already {status.value}")
        self.repo.request_cancel(run_id)
        if status in (RunStatus.AWAITING_HUMAN_REVIEW, RunStatus.CREATED):       # nothing is executing: finish it now
            state = self.repo.load_state(run_id)
            if state is not None:
                state.status = RunStatus.CANCELLED
                self.repo.sync(state)
                return RunStatus.CANCELLED
        return status

    # ---------------------------------------------------------------- access
    def get(self, run_id: str, *, actor_id: str, actor_roles: frozenset[str]) -> ResearchRunState:
        owner = self.repo.owner(run_id)
        if owner is None:
            raise ServiceError(404, "run not found")
        if owner != actor_id and not (actor_roles & {"ADMIN", "RISK_REVIEWER", "MODEL_REVIEWER", "AUDITOR"}):
            raise ServiceError(403, "you cannot view another user's run")
        state = self.repo.load_state(run_id)
        if state is None:
            raise ServiceError(404, "run not found")
        return state
