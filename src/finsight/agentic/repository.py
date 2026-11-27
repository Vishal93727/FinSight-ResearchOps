"""SQLAlchemy implementations of the ports used by the agentic service, stores and scheduler.

These mirror ``models.py`` (generated) and the existing ``research_workflow_checkpoints`` table. They are thin and mechanical;
the logic they serve is unit-tested with in-memory fakes. They need a real database to run, which this repository's
offline test suite does not have, so they are marked IMPLEMENTED_UNTESTED in docs/AGENTIC_BUILD_PLAN.md until the
integration tests in tests/integration/test_agentic_db.py are run against PostgreSQL.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from finsight.agentic import models as m
from finsight.agentic.autonomy import AutonomyAuditEvent, AutonomyLevel, DEFAULT_LEVEL
from finsight.agentic.contracts import ExecutionRecord
from finsight.agentic.state import ResearchRunState, RunStatus
from finsight.documents.models import ResearchWorkflowCheckpoint

SessionFactory = Callable[[], Session]
KEEP_CHECKPOINTS = 6


def _now() -> datetime:
    return datetime.now(UTC)


class _Scoped:
    """Short transaction per call, so a long-running worker never holds a connection open between nodes."""
    def __init__(self, factory: SessionFactory) -> None:
        self.factory = factory

    def _run(self, fn: Callable[[Session], Any], *, write: bool = True) -> Any:
        db = self.factory()
        try:
            out = fn(db)
            if write:
                db.commit()
            return out
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()


class DbCheckpointStore(_Scoped):
    """CheckpointStore over the existing ``research_workflow_checkpoints`` table (workflow_id = run id)."""

    def save(self, run_id: str, after_nodes: tuple[str, ...], state_json: str) -> None:
        snapshot = json.loads(state_json)

        def op(db: Session) -> None:
            last = db.scalar(select(func.max(ResearchWorkflowCheckpoint.sequence)).where(ResearchWorkflowCheckpoint.workflow_id == run_id)) or 0
            db.add(ResearchWorkflowCheckpoint(workflow_id=run_id, sequence=last + 1, node=(after_nodes[0] if after_nodes else "interrupt")[:80],
                                              status=str(snapshot.get("status", ""))[:32], state_snapshot=snapshot))
            db.flush()
            db.execute(delete(ResearchWorkflowCheckpoint).where(ResearchWorkflowCheckpoint.workflow_id == run_id,
                                                               ResearchWorkflowCheckpoint.sequence <= last + 1 - KEEP_CHECKPOINTS))
        self._run(op)

    def load_latest(self, run_id: str) -> str | None:
        def op(db: Session) -> str | None:
            row = db.scalar(select(ResearchWorkflowCheckpoint).where(ResearchWorkflowCheckpoint.workflow_id == run_id)
                            .order_by(ResearchWorkflowCheckpoint.sequence.desc()).limit(1))
            return json.dumps(row.state_snapshot) if row else None
        return self._run(op, write=False)


class DbRunRepository(_Scoped):
    """Implements ``RunRepository`` from service.py."""

    def __init__(self, factory: SessionFactory, checkpoints: DbCheckpointStore) -> None:
        super().__init__(factory)
        self.checkpoints = checkpoints

    def create(self, state: ResearchRunState, *, autonomy_level: int, idempotency_key: str | None, job_id: str | None) -> None:
        def op(db: Session) -> None:
            db.add(m.AgenticResearchRun(id=state.run_id, user_id=state.request.user_id, status=state.status.value, research_depth=state.request.research_depth.value,
                                        ticker=(state.request.ticker or None), research_question=state.request.research_question,
                                        request=json.loads(state.request.model_dump_json()), data_cutoff=state.data_cutoff, autonomy_level=autonomy_level,
                                        cost_limit_usd=state.cost_limit_usd, idempotency_key=idempotency_key, job_id=job_id))
        self._run(op)
        self.checkpoints.save(state.run_id, (), state.model_dump_json())      # so a worker can always load the initial state

    def attach_job(self, run_id: str, job_id: str) -> None:
        def op(db: Session) -> None:
            row = db.get(m.AgenticResearchRun, run_id)
            if row is not None:
                row.job_id = job_id
        self._run(op)

    def find_by_idempotency(self, user_id: str, key: str) -> str | None:
        return self._run(lambda db: db.scalar(select(m.AgenticResearchRun.id).where(m.AgenticResearchRun.user_id == user_id,
                                                                                   m.AgenticResearchRun.idempotency_key == key)), write=False)

    def owner(self, run_id: str) -> str | None:
        return self._run(lambda db: db.scalar(select(m.AgenticResearchRun.user_id).where(m.AgenticResearchRun.id == run_id)), write=False)

    def status(self, run_id: str) -> RunStatus | None:
        value = self._run(lambda db: db.scalar(select(m.AgenticResearchRun.status).where(m.AgenticResearchRun.id == run_id)), write=False)
        return RunStatus(value) if value else None

    def load_state(self, run_id: str) -> ResearchRunState | None:
        blob = self.checkpoints.load_latest(run_id)
        return ResearchRunState.model_validate_json(blob) if blob else None

    def sync(self, state: ResearchRunState) -> None:
        def op(db: Session) -> None:
            row = db.get(m.AgenticResearchRun, state.run_id)
            if row is None:
                return
            row.status, row.cost_usd, row.updated_at = state.status.value, float(state.cost_usd), _now()
            row.warnings, row.missing_data, row.flags, row.errors = list(state.warnings), list(state.missing_data), dict(state.flags), list(state.errors)
            report = (state.artifacts.get("report_persistence") or {}).get("report_id")
            if report:
                row.report_id = report
            if state.status in (RunStatus.COMPLETED, RunStatus.PARTIALLY_COMPLETED, RunStatus.FAILED, RunStatus.CANCELLED):
                row.completed_at = _now()
            existing = {n.node: n for n in db.scalars(select(m.AgenticNodeRun).where(m.AgenticNodeRun.run_id == state.run_id))}
            for name, rec in state.node_records.items():
                node = existing.get(name)
                if node is None:
                    db.add(m.AgenticNodeRun(run_id=state.run_id, node=name, outcome=rec.outcome.value, message=rec.message[:2000], attempts=rec.attempts,
                                            started_at=rec.started_at, finished_at=rec.finished_at))
                else:
                    node.outcome, node.message, node.attempts, node.finished_at = rec.outcome.value, rec.message[:2000], rec.attempts, rec.finished_at
        self._run(op)

    def request_cancel(self, run_id: str) -> None:
        def op(db: Session) -> None:
            row = db.get(m.AgenticResearchRun, run_id)
            if row is not None:
                row.cancel_requested = True
        self._run(op)

    def cancel_requested(self, run_id: str) -> bool:
        return bool(self._run(lambda db: db.scalar(select(m.AgenticResearchRun.cancel_requested).where(m.AgenticResearchRun.id == run_id)), write=False))

    def add_decision(self, run_id: str, decision: str, comment: str, reviewer_id: str) -> None:
        self._run(lambda db: db.add(m.AgenticHumanDecision(run_id=run_id, decision=decision, comment=comment, reviewer_id=reviewer_id)))

    def watchlist_symbols(self, user_id: str, watchlist_id: str) -> list[str] | None:
        def op(db: Session) -> list[str] | None:
            row = db.get(m.AgenticWatchlist, watchlist_id)
            return list(row.symbols) if row is not None and row.user_id == user_id else None
        return self._run(op, write=False)

    def current_autonomy(self) -> AutonomyLevel:
        return DbAutonomyStore(self.factory).level()


class DbEvidenceStore(_Scoped):
    """EvidenceLookup + writer. Evidence text is stored in full so claims are verified against the real chunk."""

    def put(self, run_id: str, rows: list[dict]) -> None:
        def op(db: Session) -> None:
            db.execute(delete(m.AgenticEvidenceItem).where(m.AgenticEvidenceItem.run_id == run_id))
            for r in rows:
                db.add(m.AgenticEvidenceItem(evidence_id=r["evidence_id"], run_id=run_id, source_id=str(r["source_id"]), chunk_id=r.get("chunk_id"),
                                             title=(r.get("title") or "")[:300], url=r.get("url"), provider=r.get("provider"), kind=r.get("kind"),
                                             source_tier=r.get("source_tier"), published_at=r.get("published_at"), text=r["text"], text_sha256=r["text_sha256"],
                                             score=r.get("score")))
        self._run(op)

    def mark_verified(self, run_id: str, evidence_ids: list[str]) -> None:
        def op(db: Session) -> None:
            for row in db.scalars(select(m.AgenticEvidenceItem).where(m.AgenticEvidenceItem.run_id == run_id, m.AgenticEvidenceItem.evidence_id.in_(evidence_ids))):
                row.verified = True
        self._run(op)

    @staticmethod
    def _dict(r: m.AgenticEvidenceItem) -> dict:
        return {"evidence_id": r.evidence_id, "source_id": r.source_id, "chunk_id": r.chunk_id, "title": r.title, "url": r.url, "provider": r.provider, "kind": r.kind,
                "source_tier": r.source_tier, "published_at": r.published_at, "text": r.text, "text_sha256": r.text_sha256, "score": r.score, "verified": r.verified}

    def get(self, run_id: str, evidence_id: str) -> dict | None:
        row = self._run(lambda db: db.scalar(select(m.AgenticEvidenceItem).where(m.AgenticEvidenceItem.run_id == run_id, m.AgenticEvidenceItem.evidence_id == evidence_id)),
                        write=False)
        return self._dict(row) if row else None

    def all(self, run_id: str) -> list[dict]:
        rows = self._run(lambda db: list(db.scalars(select(m.AgenticEvidenceItem).where(m.AgenticEvidenceItem.run_id == run_id))), write=False)
        return [self._dict(r) for r in rows]


class DbReportStore(_Scoped):
    def save(self, run_id: str, report: dict) -> str:
        def op(db: Session) -> str:
            version = (db.scalar(select(func.max(m.AgenticReport.version)).where(m.AgenticReport.run_id == run_id)) or 0) + 1
            db.add(m.AgenticReport(run_id=run_id, version=version, status=str(report.get("status", "AWAITING_REVIEW")), report=json.loads(json.dumps(report, default=str))))
            return f"{run_id}:v{version}"
        return self._run(op)

    def latest(self, run_id: str) -> dict | None:
        row = self._run(lambda db: db.scalar(select(m.AgenticReport).where(m.AgenticReport.run_id == run_id).order_by(m.AgenticReport.version.desc()).limit(1)), write=False)
        return {"version": row.version, "status": row.status, "created_at": row.created_at.isoformat(), **row.report} if row else None

    def versions(self, run_id: str) -> list[dict]:
        rows = self._run(lambda db: list(db.scalars(select(m.AgenticReport).where(m.AgenticReport.run_id == run_id).order_by(m.AgenticReport.version))), write=False)
        return [{"version": r.version, "status": r.status, "created_at": r.created_at.isoformat()} for r in rows]


class DbMonitoringStore(_Scoped):
    def subscribe(self, run_id: str, user_id: str, subject: str, monitors: list[str]) -> str:
        def op(db: Session) -> str:
            sub = m.AgenticMonitoringSubscription(run_id=run_id, user_id=user_id, subject=subject, monitors=monitors)
            db.add(sub)
            db.flush()
            return sub.id
        return self._run(op)

    def active(self) -> list[dict]:
        rows = self._run(lambda db: list(db.scalars(select(m.AgenticMonitoringSubscription).where(m.AgenticMonitoringSubscription.active.is_(True)))), write=False)
        return [{"id": r.id, "user_id": r.user_id, "subject": r.subject, "monitors": list(r.monitors), "last_checked_at": r.last_checked_at, "created_at": r.created_at} for r in rows]

    def add_alert(self, subscription_id: str, *, kind: str, severity: str, message: str, dedupe_key: str, payload: dict) -> bool:
        """Returns False when an alert with the same dedupe key already exists."""
        def op(db: Session) -> bool:
            if db.scalar(select(m.AgenticMonitoringAlert.id).where(m.AgenticMonitoringAlert.subscription_id == subscription_id, m.AgenticMonitoringAlert.dedupe_key == dedupe_key)):
                return False
            db.add(m.AgenticMonitoringAlert(subscription_id=subscription_id, kind=kind, severity=severity, message=message[:2000], dedupe_key=dedupe_key[:128],
                                            payload=json.loads(json.dumps(payload, default=str))))
            return True
        try:
            return bool(self._run(op))
        except IntegrityError:
            return False

    def touch(self, subscription_id: str) -> None:
        def op(db: Session) -> None:
            row = db.get(m.AgenticMonitoringSubscription, subscription_id)
            if row is not None:
                row.last_checked_at = _now()
        self._run(op)

    def deactivate(self, subscription_id: str, user_id: str) -> bool:
        def op(db: Session) -> bool:
            row = db.get(m.AgenticMonitoringSubscription, subscription_id)
            if row is None or row.user_id != user_id:
                return False
            row.active = False
            return True
        return bool(self._run(op))

    def alerts(self, user_id: str, *, limit: int = 100) -> list[dict]:
        def op(db: Session) -> list[dict]:
            q = (select(m.AgenticMonitoringAlert, m.AgenticMonitoringSubscription.subject).join(m.AgenticMonitoringSubscription,
                 m.AgenticMonitoringAlert.subscription_id == m.AgenticMonitoringSubscription.id)
                 .where(m.AgenticMonitoringSubscription.user_id == user_id).order_by(m.AgenticMonitoringAlert.created_at.desc()).limit(limit))
            return [{"id": a.id, "subject": subj, "kind": a.kind, "severity": a.severity, "message": a.message, "payload": a.payload, "acknowledged": a.acknowledged,
                     "created_at": a.created_at.isoformat()} for a, subj in db.execute(q).all()]
        return self._run(op, write=False)

    def acknowledge(self, alert_id: str, user_id: str) -> bool:
        def op(db: Session) -> bool:
            row = db.get(m.AgenticMonitoringAlert, alert_id)
            sub = db.get(m.AgenticMonitoringSubscription, row.subscription_id) if row else None
            if row is None or sub is None or sub.user_id != user_id:
                return False
            row.acknowledged = True
            return True
        return bool(self._run(op))


class DbExecutionAudit(_Scoped):
    """AuditSink: stores each agent execution and its tool calls (never prompts or reasoning text)."""

    def record_execution(self, record: ExecutionRecord) -> None:
        def op(db: Session) -> None:
            if db.get(m.AgenticResearchRun, record.research_run_id) is None:
                return
            db.add(m.AgenticAgentExecution(id=record.execution_id, run_id=record.research_run_id, agent_id=record.agent_id, prompt_version=record.prompt_version,
                                           status=record.status.value, attempts=record.attempts, iterations=record.iterations, error_code=record.error_code,
                                           error_message=(record.error_message or None) and record.error_message[:2000], input_tokens=record.token_usage.input_tokens,
                                           output_tokens=record.token_usage.output_tokens, cost_usd=record.execution_cost, duration_seconds=record.duration_seconds,
                                           injection_findings=list(record.injection_findings), started_at=record.started_at, finished_at=record.finished_at))
            db.flush()
            for call in record.tool_calls:
                db.add(m.AgenticToolCall(execution_id=record.execution_id, agent_id=call.agent_id, tool=call.tool, arguments=json.loads(json.dumps(call.arguments, default=str)),
                                         ok=call.ok, error_code=call.error_code, duration_seconds=call.duration_seconds, result_summary=call.result_summary))
        self._run(op)


class DbAutonomyStore(_Scoped):
    """Autonomy level (default LEVEL 1) plus the append-only audit trail of every change."""
    KEY = "autonomy_level"

    def level(self) -> AutonomyLevel:
        value = self._run(lambda db: db.scalar(select(m.AgenticSetting.value).where(m.AgenticSetting.key == self.KEY)), write=False)
        try:
            return AutonomyLevel(int(value["level"])) if value else DEFAULT_LEVEL
        except (KeyError, TypeError, ValueError):
            return DEFAULT_LEVEL          # a corrupt value can only ever fall back to the safest level

    def record(self, event: AutonomyAuditEvent, *, actor_roles: Sequence[str] = ()) -> None:
        """AutonomyAuditSink: writes the audit row and the new level in the same transaction."""
        def op(db: Session) -> None:
            digest = hashlib.sha256(json.dumps([event.actor_id, event.previous_level, event.new_level, event.reason, event.at.isoformat()]).encode()).hexdigest()
            db.add(m.AgenticAutonomyAudit(previous_level=event.previous_level, new_level=event.new_level, actor_id=event.actor_id, actor_roles=list(actor_roles),
                                          reason=event.reason, digest=digest))
            row = db.get(m.AgenticSetting, self.KEY)
            if row is None:
                db.add(m.AgenticSetting(key=self.KEY, value={"level": event.new_level}, updated_by=event.actor_id))
            else:
                row.value, row.updated_by, row.updated_at = {"level": event.new_level}, event.actor_id, _now()
        self._run(op)

    def history(self, limit: int = 50) -> list[dict]:
        rows = self._run(lambda db: list(db.scalars(select(m.AgenticAutonomyAudit).order_by(m.AgenticAutonomyAudit.created_at.desc()).limit(limit))), write=False)
        return [{"id": r.id, "previous_level": r.previous_level, "new_level": r.new_level, "actor_id": r.actor_id, "reason": r.reason, "digest": r.digest,
                 "created_at": r.created_at.isoformat()} for r in rows]


class DbAgentSettings(_Scoped):
    """Runtime enable/disable switches (admin only). Config can enable agents too; both must allow."""

    def enabled(self) -> set[str]:
        return set(self._run(lambda db: list(db.scalars(select(m.AgenticAgentSetting.agent_id).where(m.AgenticAgentSetting.enabled.is_(True)))), write=False))

    def set_enabled(self, agent_id: str, enabled: bool, user_id: str) -> None:
        def op(db: Session) -> None:
            row = db.get(m.AgenticAgentSetting, agent_id)
            if row is None:
                db.add(m.AgenticAgentSetting(agent_id=agent_id, enabled=enabled, updated_by=user_id))
            else:
                row.enabled, row.updated_by, row.updated_at = enabled, user_id, _now()
        self._run(op)


def purge_old_checkpoints(db: Session, older_than_days: int = 30) -> int:
    cutoff = _now() - timedelta(days=older_than_days)
    result = db.execute(delete(ResearchWorkflowCheckpoint).where(ResearchWorkflowCheckpoint.created_at < cutoff, ResearchWorkflowCheckpoint.status.in_(
        [s.value for s in (RunStatus.COMPLETED, RunStatus.PARTIALLY_COMPLETED, RunStatus.CANCELLED, RunStatus.FAILED)])))
    return int(result.rowcount or 0)
