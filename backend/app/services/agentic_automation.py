"""Scheduled agentic jobs (autonomy Level 2+). Pure orchestration over provider ports and the database.

Hard limits, enforced by construction rather than by policy text
- Nothing here imports the paper order service, creates PaperOrder/PaperFill/PaperLedgerEntry rows, or calls an LLM agent with tools.
- Mark-to-market only writes ``agentic_paper_marks`` and refreshes ``paper_positions.mark_price`` from quotes that passed validation.
- A provider failure is reported in the schedule status; no substitute price is ever written.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from finsight.agentic import models as m
from finsight.agentic.contracts import ExecutionMode
from finsight.agentic.evaluation import run_suite
from finsight.agentic.pipeline import build_deps
from finsight.agentic.providers.http import ProviderError
from finsight.agentic.scheduler_logic import ScheduleKind, check_subscription, is_due, mark_to_market, validate_schedule, validated_quote
from finsight.agentic.state import ResearchDepth, ResearchRequest
from finsight.core.config import get_settings
from finsight.execution.models import PaperAccount, PaperPosition


def _now() -> datetime:
    return datetime.now(UTC)


class Ports:
    """Adapts the configured providers to the monitoring ports. Methods raise ProviderError when a provider is missing or failing."""
    def __init__(self) -> None:
        self.settings = get_settings()
        self.deps = build_deps(self.settings)

    def _need(self, name: str) -> Any:
        dep = getattr(self.deps, name)
        if dep is None:
            raise ProviderError("NOT_CONFIGURED", f"{name} provider is not configured", provider=name)
        return dep

    def quote(self, symbol: str):
        return self._need("market").quote(symbol)

    def filings_since(self, symbol: str, since: datetime) -> list[dict]:
        sec = self._need("sec")
        cik, _ = sec.resolve_cik(symbol)
        return [f.model_dump(mode="json") for f in sec.submissions(cik, forms=("10-K", "10-Q", "8-K"), limit=20) if f.filing_date > since]

    def news_since(self, symbol: str, since: datetime) -> list[dict]:
        return [n.model_dump(mode="json") for n in self._need("news").search(symbol, limit=30) if n.published_at > since]

    def upcoming_earnings(self, symbol: str, within_days: int) -> list[dict]:
        horizon = _now().date() + timedelta(days=within_days)
        return [e.model_dump(mode="json") for e in self._need("earnings").calendar(symbol, "3month") if _now().date() <= e.report_date <= horizon]


# ---------------------------------------------------------------- job kinds (each returns (status, message))
def refresh_quotes(db: Session, config: dict, ports: Ports) -> tuple[str, str]:
    symbols = [str(s).upper() for s in config.get("symbols", [])]
    if not symbols:
        symbols = sorted({s.subject for s in db.scalars(select(m.AgenticMonitoringSubscription).where(m.AgenticMonitoringSubscription.active.is_(True)))})
    if not symbols:
        return "SKIPPED", "no symbols configured and no active monitoring subscriptions"
    now, stored, failed = _now(), 0, []
    for symbol in symbols[:25]:
        vq = validated_quote(ports, symbol, now, max_age_minutes=ports.settings.agentic_quote_max_age_minutes)
        if vq.quote is None:
            failed.append(f"{symbol}: {vq.issue}")
            continue
        q = vq.quote
        db.add(m.AgenticMarketQuote(symbol=symbol, price=q.price, as_of=q.as_of, resolution=q.resolution, provider=q.provider, previous_close=q.previous_close, volume=q.volume,
                                    currency=q.currency, fetched_at=now, usable_for_paper_pricing=vq.usable, quality_issue=vq.issue))
        stored += 1
    db.commit()
    return ("OK" if not failed else "PARTIAL" if stored else "FAILED"), f"stored {stored} quote(s)" + (f"; failed: {'; '.join(failed)[:400]}" if failed else "")


def run_mark_to_market(db: Session, config: dict, ports: Ports) -> tuple[str, str]:
    account_id = config.get("paper_account_id") or ports.settings.agentic_paper_account_id
    if not account_id:
        return "SKIPPED", "no paper account configured (config.paper_account_id or AGENTIC_PAPER_ACCOUNT_ID)"
    account = db.get(PaperAccount, account_id)
    if account is None:
        return "FAILED", "paper account not found"
    positions = list(db.scalars(select(PaperPosition).where(PaperPosition.account_id == account_id, PaperPosition.quantity != 0)))
    now = _now()
    quotes = {p.symbol: validated_quote(ports, p.symbol, now, max_age_minutes=ports.settings.agentic_quote_max_age_minutes) for p in positions}
    result = mark_to_market([{"symbol": p.symbol, "quantity": float(p.quantity), "average_entry_price": float(p.average_entry_price)} for p in positions], float(account.cash_balance), quotes, now)
    db.add(m.AgenticPaperMark(paper_account_id=account_id, as_of=now, market_value=result["market_value"], cash=result["cash"], equity=result["equity"] or 0.0,
                              positions=result["positions"], skipped=result["skipped"]))
    marked = {p["symbol"]: p["mark_price"] for p in result["positions"]}
    for p in positions:                                       # only validated quotes refresh the displayed mark
        if p.symbol in marked:
            p.mark_price = Decimal(str(marked[p.symbol]))
    db.commit()
    status = "OK" if result["complete"] else "PARTIAL"
    return status, f"marked {len(marked)} of {len(positions)} position(s)" + ("" if result["complete"] else f"; skipped {len(result['skipped'])} without a validated quote (equity not reported)")


def run_monitoring(db: Session, config: dict, ports: Ports) -> tuple[str, str]:
    now, created, notes, subs = _now(), 0, [], list(db.scalars(select(m.AgenticMonitoringSubscription).where(m.AgenticMonitoringSubscription.active.is_(True))))
    if not subs:
        return "SKIPPED", "no active monitoring subscriptions"
    for sub in subs:
        since = sub.last_checked_at or sub.created_at
        report_age = (now - sub.created_at).days
        alerts, sub_notes = check_subscription(sub.subject, sub.monitors or [], since, ports, now, report_age_days=report_age)
        notes += [f"{sub.subject} {n}" for n in sub_notes]
        for a in alerts:
            exists = db.scalar(select(m.AgenticMonitoringAlert.id).where(m.AgenticMonitoringAlert.subscription_id == sub.id, m.AgenticMonitoringAlert.dedupe_key == a.dedupe_key[:128]))
            if exists:
                continue
            db.add(m.AgenticMonitoringAlert(subscription_id=sub.id, kind=a.kind, severity=a.severity, message=a.message[:2000], dedupe_key=a.dedupe_key[:128], payload=_json_safe(a.payload)))
            db.add(m.AgenticNotification(user_id=sub.user_id, kind=a.kind, title=f"{sub.subject}: {a.kind.replace('_', ' ').title()}", body=a.message[:1000], link="/monitoring"))
            created += 1
        if not sub_notes:                                    # a source that failed is re-checked from the same point next time
            sub.last_checked_at = now
    db.commit()
    return ("OK" if not notes else "PARTIAL"), f"{len(subs)} subscription(s) checked, {created} new alert(s)" + (f"; source problems: {'; '.join(notes)[:400]}" if notes else "")


def run_scheduled_research(db: Session, config: dict, ports: Ports, *, created_by: str) -> tuple[str, str]:
    from app.services.agentic_runtime import make_service
    from app.services.jobs import enqueue_agentic_run
    if not (config.get("ticker") or config.get("watchlist_id")):
        return "FAILED", "config needs a ticker or watchlist_id"
    try:
        depth = ResearchDepth(config.get("research_depth", "QUICK_SCAN"))
        request = ResearchRequest(ticker=config.get("ticker"), watchlist_id=config.get("watchlist_id"), research_depth=depth, user_id=created_by, execution_mode=ExecutionMode.SCHEDULED,
                                  research_question=str(config.get("research_question") or "What changed recently and what are the main risks?")[:2000])
    except ValueError as exc:
        return "FAILED", f"invalid schedule config: {exc}"[:300]
    submitted = make_service().submit(user_id=created_by, request=request, cost_limit_usd=config.get("cost_limit_usd"))
    for run in submitted.runs:
        enqueue_agentic_run(run.run_id)
    return "OK", f"queued {len(submitted.runs)} research run(s)"


def run_evaluation(db: Session, config: dict, ports: Ports, *, created_by: str) -> tuple[str, str]:
    res = run_suite()
    for c in res["cases"]:
        db.add(m.AgenticEvalResult(suite=res["suite"], case_id=c["case_id"], passed=c["passed"], details=c, code_version=res["code_version"], run_by=created_by))
    db.commit()
    return ("OK" if res["passed"] == res["total"] else "FAILED"), f"{res['passed']}/{res['total']} evaluation cases passed (offline fixtures)"


def run_outcome_summary(db: Session, config: dict, ports: Ports) -> tuple[str, str]:
    """Summarises recorded outcomes per model. It never creates or edits outcome rows (those are human- or feedback-page-recorded)."""
    from finsight.feedback.models import PredictionOutcome
    from finsight.feedback.monitoring import summarize_outcomes
    since = (_now() - timedelta(days=int(config.get("days", 90)))).date()
    rows = list(db.scalars(select(PredictionOutcome).where(PredictionOutcome.realised_date >= since)))
    by: dict[str, list[PredictionOutcome]] = {}
    for r in rows:
        by.setdefault(r.model_version_id or "unlinked", []).append(r)
    parts = []
    for key, items in by.items():
        if len(items) >= 5:
            s = summarize_outcomes([i.predicted_return for i in items], [i.realised_return for i in items])
            parts.append(f"{key[:8]}: n={len(items)} {s}")
    return "OK", (f"{len(rows)} outcome(s) in window; " + (" | ".join(parts)[:600] if parts else "fewer than 5 outcomes per model, no summary"))


def run_drift_check(db: Session, config: dict, ports: Ports) -> tuple[str, str]:
    return "SKIPPED", "automated drift checks are not implemented; run a drift assessment from Feedback & Monitoring (it needs two chosen data snapshots)"


def _json_safe(value: Any) -> Any:
    import json
    return json.loads(json.dumps(value, default=str))


def execute_schedule(db: Session, schedule_id: str) -> dict:
    """Runs one schedule, re-validating it first. Records the outcome on the schedule row."""
    from finsight.agentic.repository import DbAutonomyStore
    from finsight.infrastructure.database.session import SessionLocal
    sch = db.get(m.AgenticSchedule, schedule_id)
    if sch is None:
        return {"status": "missing", "schedule_id": schedule_id}
    problems = validate_schedule(sch.kind, sch.interval_minutes, sch.config or {}, autonomy_level=int(DbAutonomyStore(SessionLocal).level()))
    if problems:
        sch.last_run_at, sch.last_status, sch.last_message = _now(), "BLOCKED", "; ".join(problems)[:500]
        db.commit()
        return {"status": "blocked", "problems": problems}
    ports, kind, cfg = Ports(), ScheduleKind(sch.kind), sch.config or {}
    handlers = {ScheduleKind.REFRESH_QUOTES: lambda: refresh_quotes(db, cfg, ports), ScheduleKind.MARK_TO_MARKET: lambda: run_mark_to_market(db, cfg, ports),
                ScheduleKind.MONITORING_CHECK: lambda: run_monitoring(db, cfg, ports), ScheduleKind.SCHEDULED_RESEARCH: lambda: run_scheduled_research(db, cfg, ports, created_by=sch.created_by),
                ScheduleKind.OUTCOME_EVALUATION: lambda: run_outcome_summary(db, cfg, ports), ScheduleKind.DRIFT_CHECK: lambda: run_drift_check(db, cfg, ports),
                ScheduleKind.EVALUATION_SUITE: lambda: run_evaluation(db, cfg, ports, created_by=sch.created_by)}
    try:
        status, message = handlers[kind]()
    except Exception as exc:  # noqa: BLE001 - a failing job is recorded, never silent
        db.rollback()
        sch = db.get(m.AgenticSchedule, schedule_id)
        status, message = "FAILED", f"{type(exc).__name__}: {exc}"[:500]
    if sch is not None:
        sch.last_run_at, sch.last_status, sch.last_message = _now(), status, message[:1000]
        db.commit()
    return {"status": status.lower(), "message": message}


def due_schedule_ids(db: Session) -> list[str]:
    now = _now()
    return [s.id for s in db.scalars(select(m.AgenticSchedule).where(m.AgenticSchedule.enabled.is_(True))) if is_due(s.last_run_at, s.interval_minutes, now)]
