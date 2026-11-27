"""Autonomy levels and human control (Part 31). The default is LEVEL 1 and an LLM can never raise it."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import IntEnum
from typing import Protocol

from finsight.agentic.contracts import ExecutionMode
from finsight.agentic.errors import AgentError, AgentErrorCode


class AutonomyLevel(IntEnum):
    ASSISTED_RESEARCH = 1
    SCHEDULED_RESEARCH = 2
    CONTROLLED_PAPER_OPERATIONS = 3


DEFAULT_LEVEL = AutonomyLevel.ASSISTED_RESEARCH
LEVEL_TO_MODE = {AutonomyLevel.ASSISTED_RESEARCH: ExecutionMode.ASSISTED,
                 AutonomyLevel.SCHEDULED_RESEARCH: ExecutionMode.SCHEDULED,
                 AutonomyLevel.CONTROLLED_PAPER_OPERATIONS: ExecutionMode.CONTROLLED_PAPER}
AUTONOMY_ADMIN_ROLES = frozenset({"ADMIN"})


@dataclass(frozen=True)
class AutonomyAuditEvent:
    """Immutable record; ``digest`` lets storage detect later tampering."""
    actor_id: str
    actor_kind: str
    previous_level: int
    new_level: int
    reason: str
    at: datetime

    @property
    def digest(self) -> str:
        body = json.dumps([self.actor_id, self.actor_kind, self.previous_level, self.new_level, self.reason, self.at.isoformat()])
        return hashlib.sha256(body.encode()).hexdigest()


class AutonomyAuditSink(Protocol):
    def record(self, event: AutonomyAuditEvent) -> None: ...


class InMemoryAutonomyAudit:
    def __init__(self) -> None:
        self.events: list[AutonomyAuditEvent] = []

    def record(self, event: AutonomyAuditEvent) -> None:
        self.events.append(event)


def change_autonomy_level(*, current: AutonomyLevel, requested: AutonomyLevel, actor_id: str, actor_roles: frozenset[str],
                          actor_is_llm: bool, reason: str, audit: AutonomyAuditSink,
                          paper_order_permissions_configured: bool = False) -> AutonomyLevel:
    """Return the new level or raise PERMISSION_DENIED. Every successful change writes an audit event first."""
    if actor_is_llm:
        raise AgentError(AgentErrorCode.PERMISSION_DENIED, "an LLM cannot change autonomy levels", retryable=False)
    if not (actor_roles & AUTONOMY_ADMIN_ROLES):
        raise AgentError(AgentErrorCode.PERMISSION_DENIED, "changing the autonomy level requires the ADMIN role", retryable=False)
    if not reason.strip():
        raise AgentError(AgentErrorCode.PERMISSION_DENIED, "a reason is required", retryable=False)
    if requested is AutonomyLevel.CONTROLLED_PAPER_OPERATIONS and not paper_order_permissions_configured:
        raise AgentError(AgentErrorCode.PERMISSION_DENIED,
                         "level 3 requires explicitly configured paper-order permissions", retryable=False)
    audit.record(AutonomyAuditEvent(actor_id, "user", int(current), int(requested), reason.strip(), datetime.now(UTC)))
    return requested
