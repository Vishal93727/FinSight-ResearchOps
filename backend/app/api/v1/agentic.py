"""Agentic research API (Parts 31-32): runs, agents, review, monitoring, automation, provider data and evaluation.

Rules enforced here
- Every run is owned by the caller; the owner comes from the session, never from the payload.
- Reports, evidence and node messages are returned; prompts, tool arguments and reasoning text are not.
- Autonomy can only be raised by an ADMIN through ``PUT /agentic/autonomy`` (audited); no agent can reach that route.
- Provider endpoints report NOT_CONFIGURED or UNAVAILABLE honestly; they never return demo data.
"""
from __future__ import annotations

import json
import time
from datetime import UTC, date, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.schemas.agentic import (AgentToggle, AutonomyChange, DecisionCreate, PaperProposalDecision, RunCreate, RunSummary, ScheduleCreate, SubscriptionCreate,
                                 WatchlistCreate)
from app.services.agentic_runtime import effective_enabled_agents, make_service, run_repository
from app.services.audit import record_audit
from app.services.jobs import enqueue_agentic_run, enqueue_agentic_schedule
from finsight.agentic import models as m
from finsight.agentic import analytics as an
from finsight.agentic.autonomy import AutonomyLevel, change_autonomy_level
from finsight.agentic.catalog import build_default_agents, build_default_prompts
from finsight.agentic.contracts import AgentContext
from finsight.agentic.errors import AgentError
from finsight.agentic.evaluation import list_cases, run_suite
from finsight.agentic.pipeline import build_deps
from finsight.agentic.providers.http import ProviderError
from finsight.agentic.repository import DbAgentSettings, DbAutonomyStore, DbMonitoringStore, DbReportStore
from finsight.agentic.scheduler_logic import validate_schedule
from finsight.agentic.service import ServiceError
from finsight.agentic.sources import POLICY, TIERS
from finsight.agentic.state import TERMINAL, ResearchRequest, RunStatus
from finsight.agentic.toolimpl import build_registry
from finsight.core.config import get_settings
from finsight.core.security import require_roles
from finsight.identity.models import User
from finsight.infrastructure.database.session import SessionLocal, get_db

READERS = ("ADMIN", "RISK_REVIEWER", "QUANT_RESEARCHER", "PORTFOLIO_ANALYST", "RESEARCH_ANALYST", "READ_ONLY_VIEWER", "MODEL_REVIEWER", "AUDITOR")
RESEARCHERS = ("ADMIN", "RESEARCH_ANALYST", "QUANT_RESEARCHER")
Reader, Researcher, Admin = require_roles(*READERS), require_roles(*RESEARCHERS), require_roles("ADMIN")


def _roles(user: User) -> frozenset[str]:
    return frozenset(r.key for r in user.roles)


def _http(exc: ServiceError) -> HTTPException:
    return HTTPException(status_code=exc.status, detail=exc.message)


def _service_call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except ServiceError as exc:
        raise _http(exc) from exc


def _tool(name: str, user_id: str, **kwargs: Any) -> Any:
    """Calls a provider-backed tool outside any agent (the same code agents use), mapping provider failures to HTTP errors."""
    deps = build_deps(get_settings())
    spec = build_registry(deps).get(name)
    if spec is None or not spec.implemented:
        raise HTTPException(status_code=503, detail=f"{name} is not configured (missing provider key or setting)")
    ctx = AgentContext(research_run_id="interactive", execution_id="interactive", user_id=user_id, data_cutoff=datetime.now(UTC), can_create_financial_transactions=False)
    try:
        return spec.fn(ctx, **kwargs)  # type: ignore[misc]
    except ProviderError as exc:
        raise HTTPException(status_code=_provider_status(exc.code), detail=f"{exc.provider or 'provider'}: {exc.code}") from exc
    except AgentError as exc:                       # provider failures arrive wrapped as TOOL_FAILED with the provider code in the text
        text = exc.message.upper()
        code = next((c for c in ("NOT_CONFIGURED", "UNAVAILABLE", "AUTH", "RATE_LIMIT") if c in text), "")
        raise HTTPException(status_code=_provider_status(code) if code else 502, detail=exc.message[:300]) from exc


def _provider_status(code: str) -> int:
    return 503 if code in ("NOT_CONFIGURED", "UNAVAILABLE", "AUTH") else 429 if code == "RATE_LIMIT" else 502


# ====================================================================== /agentic
router = APIRouter(prefix="/agentic", tags=["agentic research"])


@router.get("/status")
def agentic_status(user: User = Depends(Reader)) -> dict:
    s = get_settings()
    d = build_deps(s)
    caps = {"market_data": d.market is not None, "news": d.news is not None, "sec_edgar": d.sec is not None, "fred": d.fred is not None, "earnings": d.earnings is not None,
            "corporate_actions": d.actions is not None, "llm": bool(s.anthropic_api_key)}
    return {"autonomy_level": int(DbAutonomyStore(SessionLocal).level()), "capabilities": caps, "enabled_agents": sorted(effective_enabled_agents()),
            "scheduler_enabled": s.agentic_scheduler_enabled, "llm_model": s.agentic_llm_model, "source_tiers": TIERS, "research_policy": list(POLICY),
            "note": "capabilities show configuration only; use /market-data/health for a live probe"}


@router.post("/runs", status_code=202)
def create_run(payload: RunCreate, request: Request, db: Session = Depends(get_db), user: User = Depends(Researcher)) -> dict:
    fields = payload.model_dump(exclude={"cost_limit_usd", "idempotency_key", "requested_sections", "selected_agents"})
    try:
        research_request = ResearchRequest(**fields, requested_sections=tuple(payload.requested_sections), selected_agents=tuple(payload.selected_agents), user_id=user.id)
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=json.loads(exc.json(include_url=False, include_context=False))) from exc
    unknown = set(payload.selected_agents) - set(build_default_agents())
    if unknown:
        raise HTTPException(status_code=422, detail=f"unknown agents: {sorted(unknown)}")
    service = make_service()
    submitted = _service_call(service.submit, user_id=user.id, request=research_request, idempotency_key=payload.idempotency_key, cost_limit_usd=payload.cost_limit_usd)
    for run in submitted.runs:
        record_audit(db, actor=user, action="agentic.run_created", resource_type="agentic_run", resource_id=run.run_id, request_id=getattr(request.state, "request_id", None),
                     details={"depth": run.request.research_depth.value, "subject": run.request.ticker or run.request.company_name})
    db.commit()
    if submitted.created:
        repo = run_repository()
        for run in submitted.runs:
            try:
                enqueue_agentic_run(run.run_id)
            except Exception as exc:  # noqa: BLE001
                run.status = RunStatus.FAILED
                run.errors.append({"code": "QUEUE_UNAVAILABLE", "message": "research worker queue is unavailable; check Redis and the worker"})
                repo.sync(run)
                raise HTTPException(status_code=503, detail="Research worker queue is unavailable; retry after checking Redis and worker status") from exc
    return {"created": submitted.created, "runs": [{"run_id": r.run_id, "status": r.status.value} for r in submitted.runs]}


@router.get("/runs", response_model=list[RunSummary])
def list_runs(status: str | None = None, ticker: str | None = None, limit: int = Query(default=50, ge=1, le=200), db: Session = Depends(get_db), user: User = Depends(Reader)):
    q = select(m.AgenticResearchRun).order_by(m.AgenticResearchRun.created_at.desc()).limit(limit)
    if not _roles(user) & {"ADMIN", "RISK_REVIEWER", "MODEL_REVIEWER", "AUDITOR"}:
        q = q.where(m.AgenticResearchRun.user_id == user.id)
    if status:
        q = q.where(m.AgenticResearchRun.status == status.upper())
    if ticker:
        q = q.where(m.AgenticResearchRun.ticker == ticker.upper())
    return list(db.scalars(q))


def _owned(run_id: str, user: User) -> None:
    _service_call(make_service().get, run_id, actor_id=user.id, actor_roles=_roles(user))


@router.get("/runs/{run_id}")
def get_run(run_id: str, user: User = Depends(Reader)) -> dict:
    state = _service_call(make_service().get, run_id, actor_id=user.id, actor_roles=_roles(user))
    return {"run_id": state.run_id, "status": state.status.value, "request": json.loads(state.request.model_dump_json(exclude={"user_id"})), "data_cutoff": state.data_cutoff.isoformat(),
            "cost_usd": state.cost_usd, "cost_limit_usd": state.cost_limit_usd, "warnings": state.warnings, "missing_data": state.missing_data, "errors": state.errors,
            "flags": state.flags, "agent_statuses": {k: v.value for k, v in state.agent_statuses.items()},
            "nodes": [{"node": r.name, "outcome": r.outcome.value, "message": r.message, "attempts": r.attempts, "started_at": r.started_at.isoformat(), "finished_at": r.finished_at.isoformat()}
                      for r in state.node_records.values()],
            "human_review": state.artifacts.get("human_review"), "data_sources": state.artifacts.get("data_source_health_check")}


def _snapshot(run_id: str) -> dict | None:
    db = SessionLocal()
    try:
        run = db.get(m.AgenticResearchRun, run_id)
        if run is None:
            return None
        nodes = db.scalars(select(m.AgenticNodeRun).where(m.AgenticNodeRun.run_id == run_id).order_by(m.AgenticNodeRun.finished_at))
        return {"status": run.status, "cost_usd": run.cost_usd, "nodes": [{"node": n.node, "outcome": n.outcome, "message": n.message[:300]} for n in nodes],
                "warnings": len(run.warnings or [])}
    finally:
        db.close()


@router.get("/runs/{run_id}/events")
def run_events(run_id: str, user: User = Depends(Reader)) -> StreamingResponse:
    """Server-sent progress events. Only node names, outcomes and short status messages are streamed; no reasoning text."""
    _owned(run_id, user)
    stop = {s.value for s in TERMINAL} | {RunStatus.AWAITING_HUMAN_REVIEW.value}

    def stream():
        last = None
        for _ in range(600):                                # at most ~10 minutes per connection; the client reconnects
            snap = _snapshot(run_id)
            if snap is None:
                yield "event: error\ndata: {\"detail\": \"run not found\"}\n\n"
                return
            payload = json.dumps(snap)
            if payload != last:
                yield f"event: progress\ndata: {payload}\n\n"
                last = payload
            if snap["status"] in stop:
                yield "event: end\ndata: {}\n\n"
                return
            time.sleep(1.0)
        yield "event: timeout\ndata: {}\n\n"
    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.post("/runs/{run_id}/cancel")
def cancel_run(run_id: str, request: Request, db: Session = Depends(get_db), user: User = Depends(Researcher)) -> dict:
    status = _service_call(make_service().cancel, run_id, actor_id=user.id, actor_roles=_roles(user))
    record_audit(db, actor=user, action="agentic.run_cancel_requested", resource_type="agentic_run", resource_id=run_id, request_id=getattr(request.state, "request_id", None))
    db.commit()
    return {"run_id": run_id, "status": status.value, "cancel_requested": True}


@router.post("/runs/{run_id}/resume", status_code=202)
def resume_run(run_id: str, request: Request, db: Session = Depends(get_db), user: User = Depends(Researcher)) -> dict:
    """Continue a FAILED or interrupted run from its last checkpoint (completed nodes are not repeated)."""
    state = _service_call(make_service().get, run_id, actor_id=user.id, actor_roles=_roles(user))
    if state.status in (RunStatus.COMPLETED, RunStatus.PARTIALLY_COMPLETED, RunStatus.CANCELLED, RunStatus.AWAITING_HUMAN_REVIEW):
        raise HTTPException(status_code=409, detail=f"run is {state.status.value} and cannot be resumed")
    if state.status is RunStatus.FAILED:                  # a worker re-run continues from the last checkpoint
        state.status = RunStatus.COLLECTING_DATA if state.node_records else RunStatus.CREATED
    state.errors = [e for e in state.errors if e.get("code") != "QUEUE_UNAVAILABLE"]
    run_repository().sync(state)
    record_audit(db, actor=user, action="agentic.run_resumed", resource_type="agentic_run", resource_id=run_id, request_id=getattr(request.state, "request_id", None))
    db.commit()
    try:
        enqueue_agentic_run(run_id)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=503, detail="Research worker queue is unavailable") from exc
    return {"run_id": run_id, "status": "QUEUED"}


@router.post("/runs/{run_id}/decision")
def decide_run(run_id: str, payload: DecisionCreate, request: Request, db: Session = Depends(get_db), user: User = Depends(Researcher)) -> dict:
    state = _service_call(make_service().decide, run_id, decision=payload.decision, comment=payload.comment, reviewer_id=user.id, reviewer_roles=_roles(user))
    record_audit(db, actor=user, action=f"agentic.run_{payload.decision.lower()}", resource_type="agentic_run", resource_id=run_id, request_id=getattr(request.state, "request_id", None),
                 details={"comment_length": len(payload.comment)})
    db.commit()
    return {"run_id": run_id, "status": state.status.value, "decision": payload.decision}


@router.get("/runs/{run_id}/report")
def get_report(run_id: str, user: User = Depends(Reader)) -> dict:
    _owned(run_id, user)
    report = DbReportStore(SessionLocal).latest(run_id)
    if report is None:
        raise HTTPException(status_code=404, detail="no report has been generated for this run yet")
    return report


@router.get("/runs/{run_id}/report/versions")
def report_versions(run_id: str, user: User = Depends(Reader)) -> list[dict]:
    _owned(run_id, user)
    return DbReportStore(SessionLocal).versions(run_id)


@router.get("/runs/{run_id}/evidence")
def run_evidence(run_id: str, verified_only: bool = False, db: Session = Depends(get_db), user: User = Depends(Reader)) -> list[dict]:
    _owned(run_id, user)
    q = select(m.AgenticEvidenceItem).where(m.AgenticEvidenceItem.run_id == run_id).order_by(m.AgenticEvidenceItem.score.desc())
    if verified_only:
        q = q.where(m.AgenticEvidenceItem.verified.is_(True))
    return [{"evidence_id": e.evidence_id, "title": e.title, "url": e.url, "provider": e.provider, "kind": e.kind, "source_tier": e.source_tier, "published_at": e.published_at,
             "excerpt": e.text[:600], "text_sha256": e.text_sha256, "score": e.score, "verified": e.verified} for e in db.scalars(q)]


@router.get("/runs/{run_id}/executions")
def run_executions(run_id: str, db: Session = Depends(get_db), user: User = Depends(Reader)) -> list[dict]:
    """Agent audit trail: status, tokens, cost, tool names. Prompts and reasoning are not stored or returned."""
    _owned(run_id, user)
    out = []
    for e in db.scalars(select(m.AgenticAgentExecution).where(m.AgenticAgentExecution.run_id == run_id).order_by(m.AgenticAgentExecution.started_at)):
        calls = db.scalars(select(m.AgenticToolCall).where(m.AgenticToolCall.execution_id == e.id).order_by(m.AgenticToolCall.created_at))
        out.append({"execution_id": e.id, "agent_id": e.agent_id, "prompt_version": e.prompt_version, "status": e.status, "attempts": e.attempts, "iterations": e.iterations,
                    "error_code": e.error_code, "input_tokens": e.input_tokens, "output_tokens": e.output_tokens, "cost_usd": e.cost_usd, "duration_seconds": e.duration_seconds,
                    "injection_findings": e.injection_findings, "tool_calls": [{"tool": c.tool, "ok": c.ok, "error_code": c.error_code, "duration_seconds": c.duration_seconds} for c in calls]})
    return out


@router.get("/autonomy")
def get_autonomy(user: User = Depends(Reader)) -> dict:
    store = DbAutonomyStore(SessionLocal)
    return {"level": int(store.level()), "levels": {"1": "assisted research (default)", "2": "scheduled research and monitoring", "3": "controlled paper proposals (never real orders)"},
            "history": store.history(20)}


@router.put("/autonomy")
def set_autonomy(payload: AutonomyChange, request: Request, db: Session = Depends(get_db), user: User = Depends(Admin)) -> dict:
    store = DbAutonomyStore(SessionLocal)
    try:
        new = change_autonomy_level(current=store.level(), requested=AutonomyLevel(payload.level), actor_id=user.id, actor_roles=_roles(user), actor_is_llm=False, reason=payload.reason,
                                    audit=_AuditAdapter(store, _roles(user)), paper_order_permissions_configured=get_settings().agentic_paper_proposals_enabled)
    except AgentError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    record_audit(db, actor=user, action="agentic.autonomy_changed", resource_type="agentic_setting", resource_id="autonomy_level", request_id=getattr(request.state, "request_id", None),
                 details={"new_level": int(new)})
    db.commit()
    return {"level": int(new)}


class _AuditAdapter:
    def __init__(self, store: DbAutonomyStore, roles: frozenset[str]) -> None:
        self.store, self.roles = store, roles

    def record(self, event) -> None:
        self.store.record(event, actor_roles=sorted(self.roles))


# ---- paper proposals (human decision only; orders are submitted through the existing Paper Trading page)
@router.get("/paper-proposals")
def paper_proposals(db: Session = Depends(get_db), user: User = Depends(require_roles("ADMIN", "PORTFOLIO_ANALYST", "RISK_REVIEWER", "QUANT_RESEARCHER"))) -> list[dict]:
    q = select(m.AgenticPaperProposal).order_by(m.AgenticPaperProposal.created_at.desc()).limit(100)
    if "ADMIN" not in _roles(user):
        q = q.where(m.AgenticPaperProposal.created_by == user.id)
    return [{"id": p.id, "run_id": p.run_id, "account_id": p.account_id, "symbol": p.symbol, "side": p.side, "quantity": p.quantity, "reference_price": p.reference_price,
             "quote_time": p.quote_time.isoformat(), "status": p.status, "risk_preview": p.risk_preview, "created_at": p.created_at.isoformat()} for p in db.scalars(q)]


@router.post("/paper-proposals/{proposal_id}/decision")
def decide_paper_proposal(proposal_id: str, payload: PaperProposalDecision, request: Request, db: Session = Depends(get_db),
                          user: User = Depends(require_roles("ADMIN", "PORTFOLIO_ANALYST"))) -> dict:
    p = db.get(m.AgenticPaperProposal, proposal_id)
    if p is None:
        raise HTTPException(status_code=404, detail="proposal not found")
    if p.status != "PENDING_APPROVAL":
        raise HTTPException(status_code=409, detail=f"proposal is {p.status}")
    if p.quote_time < datetime.now(UTC) - timedelta(hours=24):
        p.status = "EXPIRED"
        db.commit()
        raise HTTPException(status_code=409, detail="the reference quote is older than 24 hours; the proposal expired")
    p.status, p.decided_by, p.decided_at = payload.decision, user.id, datetime.now(UTC)
    record_audit(db, actor=user, action=f"agentic.paper_proposal_{payload.decision.lower()}", resource_type="agentic_paper_proposal", resource_id=proposal_id,
                 request_id=getattr(request.state, "request_id", None))
    db.commit()
    return {"id": p.id, "status": p.status, "note": "approval does not place an order; submit it from Paper Trading"}


# ---- watchlists
@router.get("/watchlists")
def watchlists(db: Session = Depends(get_db), user: User = Depends(Reader)) -> list[dict]:
    return [{"id": w.id, "name": w.name, "symbols": w.symbols} for w in db.scalars(select(m.AgenticWatchlist).where(m.AgenticWatchlist.user_id == user.id).order_by(m.AgenticWatchlist.name))]


@router.post("/watchlists", status_code=201)
def create_watchlist(payload: WatchlistCreate, db: Session = Depends(get_db), user: User = Depends(Researcher)) -> dict:
    symbols = list(dict.fromkeys(s.strip().upper() for s in payload.symbols if s.strip()))
    if db.scalar(select(m.AgenticWatchlist.id).where(m.AgenticWatchlist.user_id == user.id, m.AgenticWatchlist.name == payload.name)):
        raise HTTPException(status_code=409, detail="a watchlist with this name already exists")
    w = m.AgenticWatchlist(user_id=user.id, name=payload.name, symbols=symbols)
    db.add(w)
    db.commit()
    return {"id": w.id, "name": w.name, "symbols": w.symbols}


@router.delete("/watchlists/{watchlist_id}", status_code=204)
def delete_watchlist(watchlist_id: str, db: Session = Depends(get_db), user: User = Depends(Researcher)) -> None:
    w = db.get(m.AgenticWatchlist, watchlist_id)
    if w is None or w.user_id != user.id:
        raise HTTPException(status_code=404, detail="watchlist not found")
    db.delete(w)
    db.commit()


# ---- notifications
@router.get("/notifications")
def notifications(db: Session = Depends(get_db), user: User = Depends(Reader)) -> list[dict]:
    q = select(m.AgenticNotification).where(m.AgenticNotification.user_id == user.id).order_by(m.AgenticNotification.created_at.desc()).limit(50)
    return [{"id": n.id, "kind": n.kind, "title": n.title, "body": n.body, "link": n.link, "read": n.read, "created_at": n.created_at.isoformat()} for n in db.scalars(q)]


@router.post("/notifications/{notification_id}/read", status_code=204)
def mark_notification(notification_id: str, db: Session = Depends(get_db), user: User = Depends(Reader)) -> None:
    n = db.get(m.AgenticNotification, notification_id)
    if n is None or n.user_id != user.id:
        raise HTTPException(status_code=404, detail="notification not found")
    n.read = True
    db.commit()


# ---- evaluation
@router.get("/evaluation/cases")
def evaluation_cases(user: User = Depends(Reader)) -> list[dict]:
    return list_cases()


@router.post("/evaluation/run")
def evaluation_run(request: Request, db: Session = Depends(get_db), user: User = Depends(require_roles("ADMIN", "QUANT_RESEARCHER", "MODEL_REVIEWER"))) -> dict:
    results = run_suite()
    for r in results["cases"]:
        db.add(m.AgenticEvalResult(suite=results["suite"], case_id=r["case_id"], passed=r["passed"], details=r, code_version=results["code_version"], run_by=user.id))
    record_audit(db, actor=user, action="agentic.evaluation_run", resource_type="agentic_eval", request_id=getattr(request.state, "request_id", None),
                 details={"passed": results["passed"], "total": results["total"]})
    db.commit()
    return results


@router.get("/evaluation/results")
def evaluation_results(limit: int = Query(default=100, ge=1, le=500), db: Session = Depends(get_db), user: User = Depends(Reader)) -> list[dict]:
    return [{"suite": r.suite, "case_id": r.case_id, "passed": r.passed, "details": r.details, "code_version": r.code_version, "created_at": r.created_at.isoformat()}
            for r in db.scalars(select(m.AgenticEvalResult).order_by(m.AgenticEvalResult.created_at.desc()).limit(limit))]


@router.get("/usage")
def usage(days: int = Query(default=30, ge=1, le=365), db: Session = Depends(get_db), user: User = Depends(Reader)) -> dict:
    """Token and cost totals per agent (cost is shown only where a model price is configured)."""
    since = datetime.now(UTC) - timedelta(days=days)
    q = select(m.AgenticAgentExecution).where(m.AgenticAgentExecution.started_at >= since)
    if "ADMIN" not in _roles(user):
        q = q.join(m.AgenticResearchRun, m.AgenticResearchRun.id == m.AgenticAgentExecution.run_id).where(m.AgenticResearchRun.user_id == user.id)
    per: dict[str, dict] = {}
    for e in db.scalars(q):
        row = per.setdefault(e.agent_id, {"executions": 0, "succeeded": 0, "failed": 0, "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0, "cost_known": True})
        row["executions"] += 1
        row["succeeded" if e.status == "SUCCEEDED" else "failed"] += 1
        row["input_tokens"] += e.input_tokens
        row["output_tokens"] += e.output_tokens
        if e.cost_usd is None:
            row["cost_known"] = False
        else:
            row["cost_usd"] += e.cost_usd
    return {"since": since.isoformat(), "agents": per}


# ====================================================================== /agents
agents_router = APIRouter(prefix="/agents", tags=["agents"])


def _agent_row(a, enabled: set[str], available: set[str]) -> dict:
    missing = sorted(a.required_dependencies - available)
    return {"agent_id": a.agent_id, "name": a.agent_name, "description": a.description, "responsibilities": list(a.responsibilities), "prompt_version": a.prompt_version,
            "model": f"{a.model_provider}/{a.model_name}", "allowed_tools": sorted(a.allowed_tools), "prohibited_actions": list(a.prohibited_actions),
            "limits": {"max_tool_calls": a.maximum_tool_calls, "max_iterations": a.maximum_iterations, "timeout_seconds": a.timeout_seconds},
            "execution_mode": a.execution_mode.value, "enabled": a.agent_id in enabled, "missing_dependencies": missing, "runnable": a.agent_id in enabled and not missing}


def _available_dependencies() -> set[str]:
    s = get_settings()
    d = build_deps(s)
    have = {"llm_provider": bool(s.anthropic_api_key), "market_data_provider": d.market, "news_provider": d.news, "sec_edgar": d.sec, "fred": d.fred, "earnings_provider": d.earnings,
            "financial_statements_provider": d.sec, "evidence_store": True, "verified_findings_store": True, "report_store": True}
    return {k for k, v in have.items() if v} | {"feature_store", "ml_runtime", "backtest_engine", "risk_engine", "governance_store", "paper_broker", "outcome_store"}


@agents_router.get("")
def list_agents(user: User = Depends(Reader)) -> list[dict]:
    enabled, available = effective_enabled_agents(), _available_dependencies()
    return [_agent_row(a, enabled, available) for a in build_default_agents().values()]


@agents_router.get("/{agent_id}")
def get_agent(agent_id: str, user: User = Depends(Reader)) -> dict:
    a = build_default_agents().get(agent_id)
    if a is None:
        raise HTTPException(status_code=404, detail="agent not found")
    return _agent_row(a, effective_enabled_agents(), _available_dependencies())


@agents_router.get("/{agent_id}/prompts")
def agent_prompts(agent_id: str, user: User = Depends(Reader)) -> list[dict]:
    """Prompt versions are governed configuration, so reviewers can read them (they are not reasoning traces)."""
    if agent_id not in build_default_agents():
        raise HTTPException(status_code=404, detail="agent not found")
    return [{"prompt_version": p.prompt_version, "release_status": p.release_status.value, "effective_timestamp": p.effective_timestamp.isoformat(), "output_schema_version": p.output_schema_version,
             "permitted_tool_list": sorted(p.permitted_tool_list), "prohibited_actions": list(p.prohibited_actions), "change_note": p.change_note, "system_instruction": p.system_instruction}
            for p in build_default_prompts().history(agent_id)]


@agents_router.put("/{agent_id}/enabled")
def toggle_agent(agent_id: str, payload: AgentToggle, request: Request, db: Session = Depends(get_db), user: User = Depends(Admin)) -> dict:
    if agent_id not in build_default_agents():
        raise HTTPException(status_code=404, detail="agent not found")
    DbAgentSettings(SessionLocal).set_enabled(agent_id, payload.enabled, user.id)
    record_audit(db, actor=user, action="agentic.agent_enabled" if payload.enabled else "agentic.agent_disabled", resource_type="agentic_agent", resource_id=agent_id,
                 request_id=getattr(request.state, "request_id", None))
    db.commit()
    return {"agent_id": agent_id, "enabled": payload.enabled}


@agents_router.get("/{agent_id}/executions")
def agent_executions(agent_id: str, limit: int = Query(default=50, ge=1, le=200), db: Session = Depends(get_db), user: User = Depends(Reader)) -> list[dict]:
    q = select(m.AgenticAgentExecution).where(m.AgenticAgentExecution.agent_id == agent_id).order_by(m.AgenticAgentExecution.started_at.desc()).limit(limit)
    if "ADMIN" not in _roles(user):
        q = q.join(m.AgenticResearchRun, m.AgenticResearchRun.id == m.AgenticAgentExecution.run_id).where(m.AgenticResearchRun.user_id == user.id)
    return [{"execution_id": e.id, "run_id": e.run_id, "status": e.status, "error_code": e.error_code, "attempts": e.attempts, "input_tokens": e.input_tokens,
             "output_tokens": e.output_tokens, "cost_usd": e.cost_usd, "duration_seconds": e.duration_seconds, "started_at": e.started_at.isoformat()} for e in db.scalars(q)]


# ====================================================================== provider data
market_router = APIRouter(prefix="/market-data", tags=["live market data"])


@market_router.get("/health")
def provider_health(user: User = Depends(Reader)) -> dict:
    """Live probe of every configured provider (uses a few API calls). Reports reachability only; it does not certify data quality."""
    s = get_settings()
    d = build_deps(s)
    probes = {"market_data": lambda: d.market.quote("SPY") if d.market else None, "news": lambda: d.news.search("SPY", limit=1) if d.news else None,
              "sec_edgar": lambda: d.sec.resolve_cik("AAPL") if d.sec else None, "fred": lambda: d.fred.observations("DGS10", start=date.today() - timedelta(days=10)) if d.fred else None}
    configured = {"market_data": d.market is not None, "news": d.news is not None, "sec_edgar": d.sec is not None, "fred": d.fred is not None}
    out = {}
    for name, probe in probes.items():
        if not configured[name]:
            out[name] = {"configured": False, "reachable": None, "error": "NOT_CONFIGURED"}
            continue
        t0 = time.monotonic()
        try:
            probe()
            out[name] = {"configured": True, "reachable": True, "latency_ms": int((time.monotonic() - t0) * 1000), "error": None}
        except ProviderError as exc:
            out[name] = {"configured": True, "reachable": False, "latency_ms": int((time.monotonic() - t0) * 1000), "error": exc.code}
    return {"checked_at": datetime.now(UTC).isoformat(), "providers": out, "llm": {"configured": bool(s.anthropic_api_key)}}


@market_router.get("/quote/{symbol}")
def quote(symbol: str, user: User = Depends(Reader)) -> dict:
    out = _tool("get_latest_quote", user.id, symbol=symbol)
    return {**out, "checked_at": datetime.now(UTC).isoformat()}


@market_router.get("/bars/{symbol}")
def bars(symbol: str, days: int = Query(default=180, ge=5, le=2000), user: User = Depends(Reader)) -> dict:
    end = datetime.now(UTC).date()
    return _tool("get_historical_bars", user.id, symbol=symbol, start=(end - timedelta(days=days)).isoformat(), end=end.isoformat())


@market_router.get("/status")
def market_status(user: User = Depends(Reader)) -> dict:
    return an.market_status(datetime.now(UTC))


@market_router.get("/indicators/{symbol}")
def indicators(symbol: str, days: int = Query(default=365, ge=30, le=2000), user: User = Depends(Reader)) -> dict:
    end = datetime.now(UTC).date()
    got = _tool("get_historical_bars", user.id, symbol=symbol, start=(end - timedelta(days=days)).isoformat(), end=end.isoformat())
    return {"symbol": symbol.upper(), "provider": got["provider"], "indicators": _tool("calculate_technical_indicators", user.id, bars=got["bars"]), "quality_issues": got["quality_issues"]}


news_router = APIRouter(prefix="/news", tags=["news"])


@news_router.get("/{symbol}")
def news(symbol: str, limit: int = Query(default=20, ge=1, le=50), user: User = Depends(Reader)) -> list[dict]:
    items = _tool("search_financial_news", user.id, query=symbol, limit=limit)
    for it in items:
        it["event_labels"] = an.classify_event(it["title"])["labels"]
        it["source_tier"] = _tool("assess_source_quality", user.id, source=it["url"])["tier"]
    return items


companies_router = APIRouter(prefix="/companies", tags=["companies"])


@companies_router.get("/{symbol}")
def company(symbol: str, user: User = Depends(Reader)) -> dict:
    ident = _tool("resolve_instrument", user.id, symbol=symbol)
    filings = _tool("get_sec_submissions", user.id, cik=ident["cik"], forms=["10-K", "10-Q", "8-K"], limit=15)
    return {**ident, "filings": filings}


@companies_router.get("/{symbol}/fundamentals")
def fundamentals(symbol: str, user: User = Depends(Reader)) -> dict:
    ident = _tool("resolve_instrument", user.id, symbol=symbol)
    cik = ident["cik"]
    return {"company": ident, "income_statement": _tool("get_income_statement", user.id, cik=cik), "balance_sheet": _tool("get_balance_sheet", user.id, cik=cik),
            "cash_flow": _tool("get_cash_flow_statement", user.id, cik=cik), "growth": _tool("calculate_growth_metrics", user.id, cik=cik),
            "ratios": _tool("get_financial_ratios", user.id, cik=cik, symbol=symbol)}


@companies_router.get("/{symbol}/earnings")
def earnings(symbol: str, user: User = Depends(Reader)) -> dict:
    ident = _tool("resolve_instrument", user.id, symbol=symbol)
    out: dict[str, Any] = {"calendar": None, "releases": None}
    try:
        out["calendar"] = _tool("get_earnings_calendar", user.id, symbol=symbol)
    except HTTPException as exc:
        out["calendar_error"] = exc.detail
    out["releases"] = _tool("get_earnings_release", user.id, cik=ident["cik"], limit=4)
    return out


macro_router = APIRouter(prefix="/macro", tags=["macro"])


@macro_router.get("/series/{series_id}")
def macro_series(series_id: str, days: int = Query(default=730, ge=30, le=7300), user: User = Depends(Reader)) -> dict:
    out = _tool("get_fred_series", user.id, series_id=series_id, start=(datetime.now(UTC).date() - timedelta(days=days)).isoformat())
    out["changes"] = _tool("calculate_macro_changes", user.id, observations=[{"date": o["date"], "value": o["value"]} for o in out["observations"]])
    return out


@macro_router.get("/yields")
def yields(user: User = Depends(Reader)) -> dict:
    return {"yields": _tool("get_treasury_yields", user.id), "source": "FRED"}


@macro_router.get("/calendar")
def macro_calendar(user: User = Depends(Reader)) -> list[dict]:
    return _tool("get_economic_release_calendar", user.id)


outcomes_router = APIRouter(prefix="/outcomes", tags=["outcomes"])


@outcomes_router.get("/market-outcome")
def market_outcome(symbol: str, forecast_date: date, horizon_sessions: int = Query(default=1, ge=1, le=60), benchmark: str = "SPY", user: User = Depends(Reader)) -> dict:
    """Realised return (and benchmark return) from provider bars, to help record a prediction outcome in Feedback & Monitoring."""
    return _tool("get_market_outcome", user.id, symbol=symbol, forecast_date=forecast_date.isoformat(), horizon_sessions=horizon_sessions, benchmark=benchmark)


# ====================================================================== monitoring
monitoring_router = APIRouter(prefix="/monitoring", tags=["monitoring"])


@monitoring_router.get("/subscriptions")
def subscriptions(db: Session = Depends(get_db), user: User = Depends(Reader)) -> list[dict]:
    q = select(m.AgenticMonitoringSubscription).where(m.AgenticMonitoringSubscription.user_id == user.id, m.AgenticMonitoringSubscription.active.is_(True))
    return [{"id": s.id, "subject": s.subject, "monitors": s.monitors, "run_id": s.run_id, "last_checked_at": s.last_checked_at.isoformat() if s.last_checked_at else None,
             "created_at": s.created_at.isoformat()} for s in db.scalars(q.order_by(m.AgenticMonitoringSubscription.created_at.desc()))]


@monitoring_router.post("/subscriptions", status_code=201)
def subscribe(payload: SubscriptionCreate, db: Session = Depends(get_db), user: User = Depends(Researcher)) -> dict:
    allowed = {"price_and_volatility", "news", "sec_filings", "earnings_calendar", "evidence_staleness"}
    if set(payload.monitors) - allowed:
        raise HTTPException(status_code=422, detail=f"unknown monitors: {sorted(set(payload.monitors) - allowed)}")
    sid = DbMonitoringStore(SessionLocal).subscribe(None, user.id, payload.symbol.upper(), payload.monitors)  # type: ignore[arg-type]
    return {"id": sid, "subject": payload.symbol.upper(), "monitors": payload.monitors}


@monitoring_router.delete("/subscriptions/{subscription_id}", status_code=204)
def unsubscribe(subscription_id: str, user: User = Depends(Researcher)) -> None:
    if not DbMonitoringStore(SessionLocal).deactivate(subscription_id, user.id):
        raise HTTPException(status_code=404, detail="subscription not found")


@monitoring_router.get("/alerts")
def alerts(limit: int = Query(default=100, ge=1, le=300), user: User = Depends(Reader)) -> list[dict]:
    return DbMonitoringStore(SessionLocal).alerts(user.id, limit=limit)


@monitoring_router.post("/alerts/{alert_id}/acknowledge", status_code=204)
def acknowledge(alert_id: str, user: User = Depends(Reader)) -> None:
    if not DbMonitoringStore(SessionLocal).acknowledge(alert_id, user.id):
        raise HTTPException(status_code=404, detail="alert not found")


# ====================================================================== automation
automation_router = APIRouter(prefix="/automation", tags=["automation"])
AutomationAdmin = require_roles("ADMIN", "QUANT_RESEARCHER")


@automation_router.get("/schedules")
def schedules(db: Session = Depends(get_db), user: User = Depends(Reader)) -> dict:
    rows = db.scalars(select(m.AgenticSchedule).order_by(m.AgenticSchedule.created_at.desc()))
    return {"scheduler_enabled": get_settings().agentic_scheduler_enabled, "autonomy_level": int(DbAutonomyStore(SessionLocal).level()),
            "schedules": [{"id": s.id, "name": s.name, "kind": s.kind, "interval_minutes": s.interval_minutes, "enabled": s.enabled, "config": s.config,
                           "last_run_at": s.last_run_at.isoformat() if s.last_run_at else None, "last_status": s.last_status, "last_message": s.last_message} for s in rows],
            "guarantee": "scheduled jobs cannot create orders or financial transactions"}


@automation_router.post("/schedules", status_code=201)
def create_schedule(payload: ScheduleCreate, request: Request, db: Session = Depends(get_db), user: User = Depends(AutomationAdmin)) -> dict:
    problems = validate_schedule(payload.kind, payload.interval_minutes, payload.config, autonomy_level=int(DbAutonomyStore(SessionLocal).level()))
    if problems:
        raise HTTPException(status_code=422, detail=problems)
    s = m.AgenticSchedule(name=payload.name, kind=payload.kind, interval_minutes=payload.interval_minutes, enabled=payload.enabled, config=payload.config, created_by=user.id)
    db.add(s)
    record_audit(db, actor=user, action="agentic.schedule_created", resource_type="agentic_schedule", request_id=getattr(request.state, "request_id", None),
                 details={"kind": payload.kind, "interval_minutes": payload.interval_minutes})
    db.commit()
    return {"id": s.id}


@automation_router.patch("/schedules/{schedule_id}")
def toggle_schedule(schedule_id: str, payload: AgentToggle, request: Request, db: Session = Depends(get_db), user: User = Depends(AutomationAdmin)) -> dict:
    s = db.get(m.AgenticSchedule, schedule_id)
    if s is None:
        raise HTTPException(status_code=404, detail="schedule not found")
    if payload.enabled:
        problems = validate_schedule(s.kind, s.interval_minutes, s.config or {}, autonomy_level=int(DbAutonomyStore(SessionLocal).level()))
        if problems:
            raise HTTPException(status_code=422, detail=problems)
    s.enabled = payload.enabled
    record_audit(db, actor=user, action="agentic.schedule_toggled", resource_type="agentic_schedule", resource_id=schedule_id, request_id=getattr(request.state, "request_id", None),
                 details={"enabled": payload.enabled})
    db.commit()
    return {"id": s.id, "enabled": s.enabled}


@automation_router.delete("/schedules/{schedule_id}", status_code=204)
def delete_schedule(schedule_id: str, db: Session = Depends(get_db), user: User = Depends(AutomationAdmin)) -> None:
    s = db.get(m.AgenticSchedule, schedule_id)
    if s is None:
        raise HTTPException(status_code=404, detail="schedule not found")
    db.delete(s)
    db.commit()


@automation_router.post("/schedules/{schedule_id}/run-now", status_code=202)
def run_schedule_now(schedule_id: str, db: Session = Depends(get_db), user: User = Depends(AutomationAdmin)) -> dict:
    s = db.get(m.AgenticSchedule, schedule_id)
    if s is None:
        raise HTTPException(status_code=404, detail="schedule not found")
    problems = validate_schedule(s.kind, s.interval_minutes, s.config or {}, autonomy_level=int(DbAutonomyStore(SessionLocal).level()))
    if problems:
        raise HTTPException(status_code=422, detail=problems)
    try:
        enqueue_agentic_schedule(schedule_id)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=503, detail="Worker queue is unavailable") from exc
    return {"id": schedule_id, "status": "QUEUED"}


ROUTERS = (router, agents_router, market_router, news_router, companies_router, macro_router, outcomes_router, monitoring_router, automation_router)
