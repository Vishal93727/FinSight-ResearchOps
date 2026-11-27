"""LLM provider abstraction. The Anthropic adapter talks to the Messages API over HTTPS.

Credentials come from the environment/config, never from a prompt. The HTTP transport is
injectable so automated tests can mock responses; a mocked test is NOT live verification.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from finsight.agentic.contracts import TokenUsage
from finsight.agentic.errors import AgentError, AgentErrorCode


@dataclass(frozen=True)
class LLMRequest:
    system: str
    messages: tuple[dict[str, str], ...]
    model: str
    max_tokens: int = 2048
    temperature: float = 0.0
    timeout_seconds: float = 60.0


@dataclass(frozen=True)
class LLMResponse:
    text: str
    usage: TokenUsage
    model: str
    stop_reason: str | None = None


class LLMProvider(Protocol):
    name: str

    def complete(self, request: LLMRequest) -> LLMResponse: ...


@dataclass(frozen=True)
class ModelPrice:
    """USD per million tokens. Supplied by configuration; the runtime never assumes prices."""
    input_per_mtok: float
    output_per_mtok: float

    def cost(self, usage: TokenUsage) -> float:
        return (usage.input_tokens * self.input_per_mtok + usage.output_tokens * self.output_per_mtok) / 1_000_000


Transport = Callable[[str, dict[str, str], dict[str, Any], float], tuple[int, dict[str, Any]]]


def _httpx_transport(url: str, headers: dict[str, str], body: dict[str, Any], timeout: float) -> tuple[int, dict[str, Any]]:
    try:
        import httpx
    except ImportError as exc:
        raise AgentError(AgentErrorCode.LLM_PROVIDER_UNAVAILABLE, "httpx is not installed", retryable=False) from exc
    try:
        response = httpx.post(url, headers=headers, json=body, timeout=timeout)
    except httpx.TimeoutException as exc:
        raise TimeoutError(str(exc)) from exc
    except httpx.HTTPError as exc:
        raise AgentError(AgentErrorCode.LLM_PROVIDER_ERROR, f"network error: {type(exc).__name__}") from exc
    try:
        payload = response.json()
    except ValueError:
        payload = {}
    return response.status_code, payload


class AnthropicMessagesProvider:
    name = "anthropic"
    API_URL = "https://api.anthropic.com/v1/messages"
    API_VERSION = "2023-06-01"

    def __init__(self, api_key: str | None, *, transport: Transport | None = None, base_url: str | None = None) -> None:
        self._api_key = (api_key or "").strip() or None
        self._transport = transport or _httpx_transport
        self._url = base_url or self.API_URL

    @property
    def configured(self) -> bool:
        return self._api_key is not None

    def complete(self, request: LLMRequest) -> LLMResponse:
        if not self._api_key:
            raise AgentError(AgentErrorCode.LLM_PROVIDER_UNAVAILABLE, "ANTHROPIC_API_KEY is not configured", retryable=False)
        headers = {"x-api-key": self._api_key, "anthropic-version": self.API_VERSION, "content-type": "application/json"}
        body = {"model": request.model, "max_tokens": request.max_tokens, "temperature": request.temperature,
                "system": request.system, "messages": list(request.messages)}
        try:
            status, payload = self._transport(self._url, headers, body, request.timeout_seconds)
        except TimeoutError as exc:
            raise AgentError(AgentErrorCode.LLM_TIMEOUT, "provider request timed out") from exc
        if status in (401, 403):
            raise AgentError(AgentErrorCode.LLM_PROVIDER_UNAVAILABLE, "provider rejected the credentials", retryable=False)
        if status == 429:
            raise AgentError(AgentErrorCode.LLM_RATE_LIMIT, "provider rate limit reached")
        if status >= 500:
            raise AgentError(AgentErrorCode.LLM_PROVIDER_ERROR, f"provider error {status}")
        if status != 200:
            raise AgentError(AgentErrorCode.LLM_PROVIDER_ERROR, f"unexpected provider status {status}", retryable=False)
        parts = payload.get("content")
        if not isinstance(parts, list):
            raise AgentError(AgentErrorCode.LLM_INVALID_RESPONSE, "provider response had no content")
        text = "".join(p.get("text", "") for p in parts if isinstance(p, dict) and p.get("type") == "text")
        usage = payload.get("usage") or {}
        return LLMResponse(text=text, model=str(payload.get("model", request.model)), stop_reason=payload.get("stop_reason"),
                           usage=TokenUsage(input_tokens=int(usage.get("input_tokens", 0)), output_tokens=int(usage.get("output_tokens", 0))))


class ScriptedProvider:
    """Deterministic provider for tests: replays queued responses or raises queued AgentErrors."""
    name = "scripted"

    def __init__(self, script: list[str | AgentError], *, usage: TokenUsage | None = None) -> None:
        self._script = list(script)
        self._usage = usage or TokenUsage(input_tokens=100, output_tokens=50)
        self.requests: list[LLMRequest] = []

    def complete(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        if not self._script:
            raise AgentError(AgentErrorCode.LLM_PROVIDER_ERROR, "script exhausted", retryable=False)
        item = self._script.pop(0)
        if isinstance(item, AgentError):
            raise item
        return LLMResponse(text=item, usage=self._usage, model=request.model, stop_reason="end_turn")
