"""Wires settings, database stores and the agentic pipeline together for the API and Celery workers."""
from __future__ import annotations

from typing import Any

from finsight.agentic.catalog import build_default_agents
from finsight.agentic.pipeline import Pipeline, build_pipeline
from finsight.agentic.platform import DbPlatformGateway
from finsight.agentic.repository import (DbAgentSettings, DbAutonomyStore, DbCheckpointStore, DbEvidenceStore, DbExecutionAudit, DbMonitoringStore,
                                         DbReportStore, DbRunRepository)
from finsight.agentic.service import AgenticService
from finsight.core.config import get_settings
from finsight.infrastructure.database.session import SessionLocal


class _SettingsView:
    """Read-only view of Settings with the admin-enabled agents merged into the config-enabled ones."""
    def __init__(self, base: Any, extra_enabled: set[str]) -> None:
        self._base, self._extra = base, extra_enabled

    def __getattr__(self, name: str) -> Any:
        if name == "agentic_enabled_agents":
            return sorted(set(self._base.agentic_enabled_agents) | self._extra)
        return getattr(self._base, name)


def checkpoint_store() -> DbCheckpointStore:
    return DbCheckpointStore(SessionLocal)


def run_repository() -> DbRunRepository:
    return DbRunRepository(SessionLocal, checkpoint_store())


def effective_enabled_agents() -> set[str]:
    configured = set(get_settings().agentic_enabled_agents)
    known = set(build_default_agents())
    return known if "*" in configured else (configured & known) | (DbAgentSettings(SessionLocal).enabled() & known)


def make_pipeline(run_id: str | None = None, user_id: str | None = None) -> Pipeline:
    settings = get_settings()
    repo = run_repository()
    level = DbAutonomyStore(SessionLocal).level()
    extra: dict[str, Any] = {}
    if settings.agentic_paper_account_id and settings.agentic_paper_notional:
        extra = {"paper_account_id": settings.agentic_paper_account_id, "paper_notional": settings.agentic_paper_notional}
    return build_pipeline(
        _SettingsView(settings, effective_enabled_agents()), platform=DbPlatformGateway(SessionLocal), audit=DbExecutionAudit(SessionLocal), store=repo.checkpoints,
        cancel_check=repo.cancel_requested, autonomy=level, paper_permission=settings.agentic_paper_proposals_enabled, evidence_store=DbEvidenceStore(SessionLocal),  # type: ignore[arg-type]
        report_store=DbReportStore(SessionLocal), monitoring=DbMonitoringStore(SessionLocal), extra_services=extra)


def make_service() -> AgenticService:
    return AgenticService(run_repository(), make_pipeline)
