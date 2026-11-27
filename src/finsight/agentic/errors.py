"""Stable error codes for the agent runtime. Codes are persisted and shown to users."""
from __future__ import annotations

from enum import StrEnum


class AgentErrorCode(StrEnum):
    AGENT_DISABLED = "AGENT_DISABLED"
    DEPENDENCY_MISSING = "DEPENDENCY_MISSING"
    LLM_PROVIDER_UNAVAILABLE = "LLM_PROVIDER_UNAVAILABLE"
    LLM_TIMEOUT = "LLM_TIMEOUT"
    LLM_RATE_LIMIT = "LLM_RATE_LIMIT"
    LLM_INVALID_RESPONSE = "LLM_INVALID_RESPONSE"
    LLM_PROVIDER_ERROR = "LLM_PROVIDER_ERROR"
    TOOL_NOT_ALLOWED = "TOOL_NOT_ALLOWED"
    TOOL_NOT_IMPLEMENTED = "TOOL_NOT_IMPLEMENTED"
    TOOL_BUDGET_EXCEEDED = "TOOL_BUDGET_EXCEEDED"
    TOOL_FAILED = "TOOL_FAILED"
    ITERATION_LIMIT = "ITERATION_LIMIT"
    TIMEOUT = "TIMEOUT"
    COST_LIMIT_EXCEEDED = "COST_LIMIT_EXCEEDED"
    OUTPUT_VALIDATION_FAILED = "OUTPUT_VALIDATION_FAILED"
    PERMISSION_DENIED = "PERMISSION_DENIED"


RETRYABLE = frozenset({
    AgentErrorCode.LLM_TIMEOUT, AgentErrorCode.LLM_RATE_LIMIT,
    AgentErrorCode.LLM_INVALID_RESPONSE, AgentErrorCode.LLM_PROVIDER_ERROR,
})


class AgentError(Exception):
    def __init__(self, code: AgentErrorCode, message: str, *, retryable: bool | None = None) -> None:
        super().__init__(f"{code.value}: {message}")
        self.code = code
        self.message = message
        self.retryable = (code in RETRYABLE) if retryable is None else retryable
