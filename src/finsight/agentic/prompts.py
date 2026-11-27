"""Versioned, reviewable agent prompts (Part 32). Versions are immutable once registered."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum


class ReleaseStatus(StrEnum):
    DRAFT = "DRAFT"
    RELEASED = "RELEASED"
    RETIRED = "RETIRED"


@dataclass(frozen=True)
class PromptVersion:
    prompt_id: str
    agent_id: str
    prompt_version: str
    system_instruction: str
    output_schema_version: str
    permitted_tool_list: frozenset[str]
    prohibited_actions: tuple[str, ...]
    release_status: ReleaseStatus
    effective_timestamp: datetime
    change_note: str = ""


class PromptRegistry:
    def __init__(self) -> None:
        self._versions: dict[tuple[str, str], PromptVersion] = {}

    def register(self, prompt: PromptVersion) -> None:
        key = (prompt.agent_id, prompt.prompt_version)
        if key in self._versions:
            raise ValueError(f"prompt {prompt.agent_id}@{prompt.prompt_version} already exists; bump the version")
        self._versions[key] = prompt

    def get(self, agent_id: str, version: str) -> PromptVersion:
        try:
            return self._versions[(agent_id, version)]
        except KeyError as exc:
            raise KeyError(f"unknown prompt {agent_id}@{version}") from exc

    def history(self, agent_id: str) -> list[PromptVersion]:
        return sorted((p for (a, _), p in self._versions.items() if a == agent_id), key=lambda p: p.effective_timestamp)

    def active(self, agent_id: str, at: datetime | None = None) -> PromptVersion:
        at = at or datetime.now(UTC)
        live = [p for p in self.history(agent_id) if p.release_status is ReleaseStatus.RELEASED and p.effective_timestamp <= at]
        if not live:
            raise KeyError(f"no released prompt for {agent_id}")
        return live[-1]
