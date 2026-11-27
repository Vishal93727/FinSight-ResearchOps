"""Tool registry and per-agent scoped toolbox (Part 24.3).

An agent never sees the application's functions, only a ``ScopedToolbox`` that exposes the
names on its allowlist, counts calls against its budget and records every call. Tools that
are declared but have no implementation fail loudly with TOOL_NOT_IMPLEMENTED instead of
returning invented data.
"""
from __future__ import annotations

import hashlib
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from finsight.agentic.contracts import AgentContext, AgentDefinition, ToolCallRecord
from finsight.agentic.errors import AgentError, AgentErrorCode


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    fn: Callable[..., Any] | None = None
    # Tools that create financial/paper transactions or change governance state.
    privileged: bool = False

    @property
    def implemented(self) -> bool:
        return self.fn is not None


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    def declare(self, name: str, description: str = "", *, privileged: bool = False) -> None:
        self._tools.setdefault(name, ToolSpec(name, description or name.replace("_", " "), None, privileged))

    def register(self, name: str, fn: Callable[..., Any], description: str = "", *, privileged: bool = False) -> None:
        existing = self._tools.get(name)
        if existing is not None and existing.implemented:
            raise ValueError(f"tool {name!r} is already registered")
        self._tools[name] = ToolSpec(name, description or name.replace("_", " "), fn, privileged)

    def get(self, name: str) -> ToolSpec | None:
        return self._tools.get(name)

    def names(self) -> frozenset[str]:
        return frozenset(self._tools)

    def implemented_names(self) -> frozenset[str]:
        return frozenset(n for n, t in self._tools.items() if t.implemented)


def _summarise(value: Any, limit: int = 240) -> str:
    text = repr(value)
    return text if len(text) <= limit else text[:limit] + "…"


class ScopedToolbox:
    def __init__(self, definition: AgentDefinition, registry: ToolRegistry, context: AgentContext) -> None:
        self._definition = definition
        self._registry = registry
        self._context = context
        self.calls: list[ToolCallRecord] = []

    @property
    def allowed(self) -> frozenset[str]:
        return self._definition.allowed_tools

    def describe(self) -> list[dict[str, str]]:
        out = []
        for name in sorted(self.allowed):
            spec = self._registry.get(name)
            if spec is not None and spec.implemented:
                out.append({"name": name, "description": spec.description})
        return out

    def _record(self, tool: str, args: dict[str, Any], ok: bool, started: float,
                code: AgentErrorCode | None = None, result: Any = None) -> None:
        self.calls.append(ToolCallRecord(
            execution_id=self._context.execution_id, agent_id=self._definition.agent_id, tool=tool,
            arguments=args, ok=ok, error_code=code.value if code else None,
            duration_seconds=round(time.monotonic() - started, 6),
            result_summary=_summarise(result) if ok else None))

    def call(self, tool: str, arguments: dict[str, Any] | None = None) -> Any:
        args = dict(arguments or {})
        started = time.monotonic()
        if tool not in self.allowed:
            self._record(tool, args, False, started, AgentErrorCode.TOOL_NOT_ALLOWED)
            raise AgentError(AgentErrorCode.TOOL_NOT_ALLOWED,
                             f"agent {self._definition.agent_id!r} may not use tool {tool!r}", retryable=False)
        if len(self.calls) >= self._definition.maximum_tool_calls:
            self._record(tool, args, False, started, AgentErrorCode.TOOL_BUDGET_EXCEEDED)
            raise AgentError(AgentErrorCode.TOOL_BUDGET_EXCEEDED, "tool-call budget exhausted", retryable=False)
        spec = self._registry.get(tool)
        if spec is None or not spec.implemented:
            self._record(tool, args, False, started, AgentErrorCode.TOOL_NOT_IMPLEMENTED)
            raise AgentError(AgentErrorCode.TOOL_NOT_IMPLEMENTED, f"tool {tool!r} has no implementation", retryable=False)
        if spec.privileged and not self._context.can_create_financial_transactions:
            self._record(tool, args, False, started, AgentErrorCode.PERMISSION_DENIED)
            raise AgentError(AgentErrorCode.PERMISSION_DENIED,
                             f"tool {tool!r} needs an explicit human-granted permission", retryable=False)
        try:
            result = spec.fn(self._context, **args)  # type: ignore[misc]
        except AgentError:
            raise
        except Exception as exc:  # tool bug or bad arguments; surfaced to the model as a failed call
            self._record(tool, args, False, started, AgentErrorCode.TOOL_FAILED)
            raise AgentError(AgentErrorCode.TOOL_FAILED, f"{tool} failed: {type(exc).__name__}: {exc}", retryable=False) from exc
        self._record(tool, args, True, started, result=result)
        return result


# ---- implemented, side-effect-free tools (used by the Evidence Verification Agent) ----------

def verify_content_hash(_ctx: AgentContext, *, text: str, expected_sha256: str) -> dict[str, Any]:
    actual = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return {"match": actual == expected_sha256.lower(), "actual_sha256": actual}


def verify_exact_quote(_ctx: AgentContext, *, source_text: str, quote: str) -> dict[str, Any]:
    quote = quote.strip()
    return {"found": bool(quote) and quote in source_text, "quote_length": len(quote)}


def verify_quote_offsets(_ctx: AgentContext, *, source_text: str, quote: str, start: int, end: int) -> dict[str, Any]:
    in_range = 0 <= start <= end <= len(source_text)
    return {"match": in_range and source_text[start:end] == quote, "in_range": in_range}


def default_registry() -> ToolRegistry:
    """Registry with every tool named in the agent specification declared, and the pure ones implemented."""
    from finsight.agentic.catalog import ALL_TOOL_NAMES, PRIVILEGED_TOOLS

    registry = ToolRegistry()
    for name in sorted(ALL_TOOL_NAMES):
        registry.declare(name, privileged=name in PRIVILEGED_TOOLS)
    registry.register("verify_content_hash", verify_content_hash, "Compare SHA-256 of text with the stored hash")
    registry.register("verify_exact_quote", verify_exact_quote, "Check a quote appears verbatim in the source text")
    registry.register("verify_quote_offsets", verify_quote_offsets, "Check a quote matches the source at given offsets")
    return registry
