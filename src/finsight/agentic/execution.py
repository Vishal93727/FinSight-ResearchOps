"""AgentExecutionService: runs one agent under hard limits and records an audit trail.

Model protocol (provider-neutral JSON, no hidden reasoning is requested or stored):
  {"action": "tool", "tool": "<name>", "arguments": {...}}
  {"action": "final", "output": {...}}
"""
from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Protocol

from pydantic import ValidationError

from finsight.agentic.contracts import (
    AgentContext, AgentDefinition, AgentInput, AgentOutput, AgentStatus, ExecutionRecord, ModelMetadata, TokenUsage,
)
from finsight.agentic.errors import AgentError, AgentErrorCode
from finsight.agentic.injection import wrap_untrusted_evidence
from finsight.agentic.llm import LLMProvider, LLMRequest, ModelPrice
from finsight.agentic.tools import ScopedToolbox, ToolRegistry
from finsight.agentic.validator import AgentResultValidator

_OUTPUT_KEYS = ("executive_summary", "findings", "factual_claims", "analytical_interpretations", "evidence_ids",
                "source_ids", "calculations", "conflicts", "missing_information", "limitations", "follow_up_questions")
_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.I)

PROTOCOL = (
    "Respond with exactly one JSON object and nothing else.\n"
    'To use a tool: {"action":"tool","tool":"<allowed tool name>","arguments":{...}}\n'
    'To finish: {"action":"final","output":{' + ",".join(f'"{k}":...' for k in _OUTPUT_KEYS) + "}}\n"
    "Every entry in factual_claims must list evidence_ids taken from the supplied evidence. Put opinions in "
    "analytical_interpretations, never in factual_claims. Report gaps in missing_information; never invent data."
)


class AuditSink(Protocol):
    def record_execution(self, record: ExecutionRecord) -> None: ...


class InMemoryAuditSink:
    def __init__(self) -> None:
        self.records: list[ExecutionRecord] = []

    def record_execution(self, record: ExecutionRecord) -> None:
        self.records.append(record)


def _parse_json(text: str) -> dict[str, Any]:
    cleaned = _FENCE.sub("", text.strip()).strip()
    try:
        value = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise AgentError(AgentErrorCode.LLM_INVALID_RESPONSE, "response was not valid JSON") from exc
    if not isinstance(value, dict):
        raise AgentError(AgentErrorCode.LLM_INVALID_RESPONSE, "response JSON must be an object")
    return value


class AgentExecutionService:
    def __init__(self, registry: ToolRegistry, provider: LLMProvider, *, validator: AgentResultValidator | None = None,
                 audit: AuditSink | None = None, price: ModelPrice | None = None,
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic) -> None:
        self._registry = registry
        self._provider = provider
        self._validator = validator or AgentResultValidator()
        self._audit = audit
        self._price = price
        self._sleep = sleep
        self._clock = clock

    # -- public -------------------------------------------------------------------------------
    def run(self, definition: AgentDefinition, agent_input: AgentInput, context: AgentContext
            ) -> tuple[ExecutionRecord, AgentOutput | None]:
        started_at = datetime.now(UTC)
        t0 = self._clock()
        toolbox = ScopedToolbox(definition, self._registry, context)
        usage = TokenUsage()
        iterations = 0
        attempts = 0
        findings: tuple[str, ...] = ()
        output: AgentOutput | None = None
        error: AgentError | None = None
        try:
            self._preflight(definition, context)
            _, findings = wrap_untrusted_evidence(agent_input.evidence)
            policy = definition.retry_policy
            delay = policy.backoff_seconds
            while True:
                attempts += 1
                try:
                    output, usage, used = self._attempt(definition, agent_input, context, toolbox, usage, t0)
                    iterations += used
                    break
                except AgentError as exc:
                    iterations += getattr(exc, "iterations", 0)
                    usage = getattr(exc, "usage", usage)
                    if not exc.retryable or attempts >= policy.max_attempts:
                        raise
                    if self._clock() - t0 + delay >= definition.timeout_seconds:
                        raise AgentError(AgentErrorCode.TIMEOUT, "no time left for another attempt", retryable=False) from exc
                    self._sleep(delay)
                    delay *= policy.backoff_multiplier
        except AgentError as exc:
            error = exc
        duration = self._clock() - t0
        cost = self._price.cost(usage) if self._price else None
        if output is not None:
            output = output.model_copy(update={"execution_duration": round(duration, 4), "execution_cost": cost,
                                               "token_usage": usage})
        record = ExecutionRecord(
            execution_id=context.execution_id, research_run_id=context.research_run_id, agent_id=definition.agent_id,
            prompt_version=definition.prompt_version, status=output.status if output else AgentStatus.FAILED,
            attempts=attempts, iterations=iterations, tool_calls=tuple(toolbox.calls),
            error_code=error.code.value if error else None, error_message=error.message if error else None,
            token_usage=usage, execution_cost=cost, duration_seconds=round(duration, 4),
            started_at=started_at, finished_at=datetime.now(UTC), injection_findings=findings)
        if self._audit is not None:
            self._audit.record_execution(record)
        return record, output

    # -- internals ----------------------------------------------------------------------------
    def _preflight(self, definition: AgentDefinition, context: AgentContext) -> None:
        if not definition.enabled_status:
            raise AgentError(AgentErrorCode.AGENT_DISABLED, f"agent {definition.agent_id!r} is disabled", retryable=False)
        missing = sorted(definition.required_dependencies - context.available_dependencies)
        if missing:
            raise AgentError(AgentErrorCode.DEPENDENCY_MISSING, f"missing dependencies: {', '.join(missing)}", retryable=False)
        if context.can_create_financial_transactions:
            raise AgentError(AgentErrorCode.PERMISSION_DENIED, "LLM agents cannot be granted financial-transaction rights", retryable=False)
        if context.cost_limit_usd is not None and self._price is None:
            raise AgentError(AgentErrorCode.COST_LIMIT_EXCEEDED, "a cost limit is set but the model price is unknown", retryable=False)

    def _check_budget(self, definition: AgentDefinition, context: AgentContext, usage: TokenUsage, t0: float) -> None:
        if self._clock() - t0 >= definition.timeout_seconds:
            raise AgentError(AgentErrorCode.TIMEOUT, f"exceeded {definition.timeout_seconds}s", retryable=False)
        if context.cost_limit_usd is not None and self._price is not None and self._price.cost(usage) > context.cost_limit_usd:
            raise AgentError(AgentErrorCode.COST_LIMIT_EXCEEDED, "cost limit exceeded", retryable=False)

    def _system(self, definition: AgentDefinition, toolbox: ScopedToolbox) -> str:
        tools = json.dumps(toolbox.describe()) if toolbox.describe() else "none"
        return f"{definition.system_prompt}\n\nAvailable tools: {tools}\n\n{PROTOCOL}"

    def _attempt(self, definition: AgentDefinition, agent_input: AgentInput, context: AgentContext,
                 toolbox: ScopedToolbox, usage: TokenUsage, t0: float) -> tuple[AgentOutput, TokenUsage, int]:
        evidence_block, _ = wrap_untrusted_evidence(agent_input.evidence)
        first = f"Task: {agent_input.task}\nParameters: {json.dumps(agent_input.parameters, default=str)}\n\n{evidence_block}"
        messages: list[dict[str, str]] = [{"role": "user", "content": first}]
        system = self._system(definition, toolbox)
        used = 0
        try:
            while used < definition.maximum_iterations:
                self._check_budget(definition, context, usage, t0)
                remaining = max(0.1, definition.timeout_seconds - (self._clock() - t0))
                response = self._provider.complete(LLMRequest(system=system, messages=tuple(messages), model=definition.model_name,
                                                              timeout_seconds=remaining))
                used += 1
                usage = usage.plus(response.usage)
                self._check_budget(definition, context, usage, t0)
                payload = _parse_json(response.text)
                action = payload.get("action")
                if action == "tool":
                    name = str(payload.get("tool", ""))
                    args = payload.get("arguments") if isinstance(payload.get("arguments"), dict) else {}
                    messages.append({"role": "assistant", "content": response.text})
                    try:
                        result = toolbox.call(name, args)
                        body = {"tool": name, "ok": True, "result": result}
                    except AgentError as exc:
                        if exc.code in (AgentErrorCode.TOOL_BUDGET_EXCEEDED,):
                            raise
                        body = {"tool": name, "ok": False, "error_code": exc.code.value, "error": exc.message}
                    text = json.dumps(body, default=str)
                    messages.append({"role": "user", "content": "<untrusted_tool_result>\n" + text + "\n</untrusted_tool_result>"})
                    continue
                if action == "final":
                    return self._finalise(definition, context, agent_input, payload.get("output"), response, usage), usage, used
                raise AgentError(AgentErrorCode.LLM_INVALID_RESPONSE, "response had no valid action")
            raise AgentError(AgentErrorCode.ITERATION_LIMIT, f"no final answer within {definition.maximum_iterations} iterations", retryable=False)
        except AgentError as exc:
            exc.iterations = used  # type: ignore[attr-defined]
            exc.usage = usage  # type: ignore[attr-defined]
            raise

    def _finalise(self, definition: AgentDefinition, context: AgentContext, agent_input: AgentInput,
                  raw: Any, response: Any, usage: TokenUsage) -> AgentOutput:
        if not isinstance(raw, dict):
            raise AgentError(AgentErrorCode.LLM_INVALID_RESPONSE, "final output must be an object")
        body = {k: raw[k] for k in _OUTPUT_KEYS if k in raw}
        missing = body.get("missing_information") or []
        body.update(research_run_id=context.research_run_id, agent_id=definition.agent_id, execution_id=context.execution_id,
                    status=AgentStatus.PARTIAL if missing else AgentStatus.SUCCEEDED,
                    model_metadata=ModelMetadata(provider=definition.model_provider, model_name=response.model or definition.model_name,
                                                 prompt_version=definition.prompt_version))
        try:
            output = AgentOutput.model_validate(body)
        except ValidationError as exc:
            raise AgentError(AgentErrorCode.LLM_INVALID_RESPONSE, f"output failed schema validation: {exc.error_count()} error(s)") from exc
        self._validator.validate(output, definition, context, agent_input.evidence)
        return output
