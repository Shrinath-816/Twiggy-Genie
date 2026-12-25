"""Centralized multi-provider LLM fallback gateway (Gemini -> OpenAI -> Grok).
Normalizes request/response formats, classifies retryable vs. client errors, and logs provider usage without secrets.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import threading
import time
from abc import ABC, abstractmethod
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Sequence

logger = logging.getLogger("twiggy.llm_gateway")

DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
DEFAULT_OPENAI_MODEL = "gpt-6-luna"
DEFAULT_GROK_MODEL = "grok-4.7"
XAI_BASE_URL = "https://api.grok.com/v1"
DEFAULT_TIMEOUT_SECONDS = 30.0

_SECRET_SCRUB_RE = re.compile(
    r"(?:Bearer\s+[A-Za-z0-9._\-]+|AIza[0-9A-Za-z_\-]{10,}|sk-[A-Za-z0-9_\-]{10,}|xai-[A-Za-z0-9_\-]{10,})",
    re.I,
)


# ---------- Shared Types & Exceptions ----------


@dataclass
class ToolCallSpec:
    name: str
    args: dict[str, Any] = field(default_factory=dict)


@dataclass
class LLMResponse:
    text: str = ""
    tool_calls: list[ToolCallSpec] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    raw_model_content: dict[str, Any] | None = None
    provider: str | None = None
    model: str | None = None
    latency_ms: int = 0
    fallback_attempts: int = 0


class LLMQuotaError(Exception):
    """Raised when all attempted LLM providers failed due to quota or rate limits."""


class LLMUnavailableError(Exception):
    """Raised when no configured LLM provider succeeded (outage, timeout, missing keys, auth)."""


class LLMClientError(Exception):
    """Raised for non-retryable application/validation errors (must NOT trigger fallback)."""


class ProviderError(Exception):
    """Normalized internal error returned by provider adapters."""

    def __init__(
        self,
        provider: str,
        kind: str,
        message: str,
        *,
        retryable: bool,
        status_code: int | None = None,
    ) -> None:
        super().__init__(message)
        self.provider = provider
        self.kind = kind
        self.message = _scrub_secrets(message)
        self.retryable = retryable
        self.status_code = status_code


def _scrub_secrets(text: str) -> str:
    """Redact API keys and bearer tokens before errors are logged or returned.

    Truncates output to 240 characters so provider error blobs never flood logs
    or accidentally leak full request payloads.
    """
    return _SECRET_SCRUB_RE.sub("[REDACTED]", text)[:240]


def _get_timeout_seconds() -> float:
    """Read ``LLM_TIMEOUT_SECONDS`` (default 30s) used per provider attempt."""
    raw = os.environ.get("LLM_TIMEOUT_SECONDS", "").strip()
    if not raw:
        return DEFAULT_TIMEOUT_SECONDS
    try:
        val = float(raw)
        return val if val > 0 else DEFAULT_TIMEOUT_SECONDS
    except ValueError:
        return DEFAULT_TIMEOUT_SECONDS


# ---------- In-Process RPM Limiter (Gemini free-tier pacing) ----------


class AsyncRPMLimiter:
    """In-process sliding-window RPM limiter to stay inside Gemini free tier (default 15 RPM)."""

    def __init__(self, rpm: int | None = None) -> None:
        self._rpm = rpm
        self._hits: deque[float] = deque()
        self._lock = threading.Lock()

    @property
    def rpm(self) -> int:
        if self._rpm is not None:
            return self._rpm
        try:
            return max(1, int(os.environ.get("LLM_RPM", "15")))
        except ValueError:
            return 15

    async def acquire(self) -> None:
        """Wait asynchronously until one request slot opens in the 60s window.

        State change:
            Removes expired timestamps from ``self._hits`` and records the new
            call's monotonic timestamp before returning. Keeps Gemini free-tier
            traffic under ``LLM_RPM`` (default 15 requests/minute).
        """
        limit = self.rpm
        while True:
            wait_sec = 0.0
            with self._lock:
                now = time.monotonic()
                cutoff = now - 60.0
                while self._hits and self._hits[0] <= cutoff:
                    self._hits.popleft()
                if len(self._hits) < limit:
                    self._hits.append(now)
                    return
                wait_sec = max(0.05, 60.0 - (now - self._hits[0]))
            await asyncio.sleep(min(wait_sec, 5.0))


llm_rpm_limiter = AsyncRPMLimiter()


# ---------- Error Classification ----------


def _status_code_from_exc(exc: Exception) -> int | None:
    """Extract an HTTP status code from heterogeneous SDK exceptions if present."""
    for attr in ("status_code", "code"):
        val = getattr(exc, attr, None)
        if isinstance(val, int) and 100 <= val <= 599:
            return val
    resp = getattr(exc, "response", None)
    if resp is not None:
        sc = getattr(resp, "status_code", None)
        if isinstance(sc, int) and 100 <= sc <= 599:
            return sc
    return None


def classify_provider_error(exc: Exception, provider: str) -> ProviderError:
    """Normalize a provider exception and decide whether the gateway should fall back.

    Decision rules:
        - ``retryable=False``: application validation errors (``LLMClientError``,
          ``ValueError``, ``TypeError``) and HTTP 400/422. Switching providers
          would not fix a malformed request.
        - ``retryable=True``: timeouts, auth/config errors (401/403 — skip to
          next provider without retrying the same bad key), quota/429, 5xx,
          network errors, and unknown provider faults.
    """
    if isinstance(exc, ProviderError):
        return exc

    raw_msg = str(exc) or exc.__class__.__name__
    low = raw_msg.lower()
    cls_name = exc.__class__.__name__.lower()
    status = _status_code_from_exc(exc)

    # Non-retryable application-level validation errors
    if isinstance(exc, (LLMClientError, ValueError, TypeError)):
        return ProviderError(
            provider, "client_error", raw_msg, retryable=False, status_code=status
        )

    # Timeouts
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)) or "timeout" in cls_name or "timed out" in low:
        return ProviderError(
            provider, "timeout", f"{provider} request timed out", retryable=True, status_code=504
        )

    # Auth / configuration errors (do not retry same provider; move to next configured provider)
    if (
        status in (401, 403)
        or cls_name in ("authenticationerror", "permissiondeniederror")
        or "invalid api key" in low
        or "api_key_invalid" in low
        or "unauthorized" in low
        or "forbidden" in low
    ):
        return ProviderError(
            provider,
            "auth",
            f"{provider} authentication/configuration failure (HTTP {status or 'auth'})",
            retryable=True,
            status_code=status,
        )

    # Quota / rate limit (429)
    if (
        status == 429
        or cls_name == "ratelimiterror"
        or "resource_exhausted" in low
        or "insufficient_quota" in low
        or "quota" in low
        or "rate limit" in low
        or "too many requests" in low
        or "credit" in low
        or "billing" in low
    ):
        is_quota = any(k in low for k in ("quota", "resource_exhausted", "credit", "billing"))
        kind = "quota" if is_quota else "rate_limit"
        label = "quota exceeded" if is_quota else "rate limit exceeded"
        return ProviderError(
            provider, kind, f"{provider} {label}", retryable=True, status_code=status or 429
        )

    # Server-side transient errors (5xx)
    if (
        status in (500, 502, 503, 504)
        or "internalservererror" in cls_name
        or "service unavailable" in low
        or "overloaded" in low
        or "bad gateway" in low
        or "gateway timeout" in low
    ):
        return ProviderError(
            provider,
            "server_error",
            f"{provider} temporary server error (HTTP {status or '5xx'})",
            retryable=True,
            status_code=status,
        )

    # Network / connection errors
    if (
        isinstance(exc, (ConnectionError, OSError))
        or "connection" in cls_name
        or "connecterror" in cls_name
        or "network" in low
        or "unreachable" in low
    ):
        return ProviderError(
            provider,
            "connection",
            f"{provider} network/connection failure",
            retryable=True,
            status_code=status,
        )

    # Ordinary client errors (400 / 422) must NOT trigger fallback
    if status in (400, 422) or cls_name in ("badrequesterror", "unprocessableentityerror"):
        return ProviderError(
            provider,
            "client_error",
            f"{provider} rejected request (HTTP {status}): {raw_msg}",
            retryable=False,
            status_code=status,
        )

    # Unknown provider-side failure: treat as retryable so healthy fallbacks can respond
    return ProviderError(
        provider,
        "unknown",
        f"{provider} error ({exc.__class__.__name__}): {raw_msg}",
        retryable=True,
        status_code=status,
    )


# ---------- Format Converters (Canonical Gemini-dict History <-> OpenAI Chat Format) ----------


def _clean_json_schema(schema: dict[str, Any] | None) -> dict[str, Any]:
    """Strip ``$schema`` and ``title`` keys that some LLM tool parsers reject."""
    if not isinstance(schema, dict):
        return {"type": "object", "properties": {}}
    return {k: v for k, v in schema.items() if k not in ("$schema", "title")}


def _tool_decls_to_openai_tools(tool_declarations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Wrap Gemini-style function declarations into OpenAI Chat Completions tool objects."""
    tools: list[dict[str, Any]] = []
    for decl in tool_declarations:
        tools.append(
            {
                "type": "function",
                "function": {
                    "name": decl["name"],
                    "description": decl.get("description", ""),
                    "parameters": _clean_json_schema(decl.get("parameters")),
                },
            }
        )
    return tools


def _gemini_history_to_openai_messages(
    contents: list[dict[str, Any]],
    system_instruction: str,
) -> list[dict[str, Any]]:
    """Translate canonical Gemini-style history into OpenAI/Grok Chat messages.

    Why this exists:
        ``chat_sessions.messages`` stores turns in Gemini's ``{role, parts}``
        format. When Gemini fails mid-conversation, this converter lets OpenAI
        or Grok pick up the exact same conversation seamlessly—pairing each
        ``function_call`` with a synthetic ``call_N`` ID matched to its
        following ``function_response`` (and dropping Gemini-only ``thought`` parts).
    """
    messages: list[dict[str, Any]] = []
    if system_instruction:
        messages.append({"role": "system", "content": system_instruction})

    pending_call_ids: dict[str, deque[str]] = {}
    call_seq = 0

    for item in contents:
        if not isinstance(item, dict):
            continue
        role = item.get("role", "user")
        parts = item.get("parts") or []

        if role == "model":
            text_chunks: list[str] = []
            tool_calls: list[dict[str, Any]] = []
            for part in parts:
                if not isinstance(part, dict):
                    continue
                if part.get("thought"):
                    continue
                if part.get("text"):
                    text_chunks.append(str(part["text"]))
                fc = part.get("function_call")
                if isinstance(fc, dict) and fc.get("name"):
                    call_seq += 1
                    fn_name = str(fc["name"])
                    cid = f"call_{call_seq}"
                    pending_call_ids.setdefault(fn_name, deque()).append(cid)
                    tool_calls.append(
                        {
                            "id": cid,
                            "type": "function",
                            "function": {
                                "name": fn_name,
                                "arguments": json.dumps(fc.get("args") or {}, ensure_ascii=False),
                            },
                        }
                    )
            assistant_msg: dict[str, Any] = {"role": "assistant"}
            if text_chunks:
                assistant_msg["content"] = "".join(text_chunks)
            else:
                assistant_msg["content"] = None if tool_calls else ""
            if tool_calls:
                assistant_msg["tool_calls"] = tool_calls
            if text_chunks or tool_calls:
                messages.append(assistant_msg)
        else:
            text_chunks = []
            tool_responses: list[dict[str, Any]] = []
            for part in parts:
                if not isinstance(part, dict):
                    continue
                if part.get("text"):
                    text_chunks.append(str(part["text"]))
                fr = part.get("function_response")
                if isinstance(fr, dict) and fr.get("name"):
                    fn_name = str(fr["name"])
                    queue = pending_call_ids.get(fn_name)
                    cid = queue.popleft() if queue else f"call_orphan_{fn_name}"
                    tool_responses.append(
                        {
                            "role": "tool",
                            "tool_call_id": cid,
                            "content": json.dumps(fr.get("response") or {}, ensure_ascii=False),
                        }
                    )
            if tool_responses:
                messages.extend(tool_responses)
            if text_chunks:
                messages.append({"role": "user", "content": "".join(text_chunks)})

    return messages


def _build_canonical_model_content(text: str, tool_calls: list[ToolCallSpec]) -> dict[str, Any] | None:
    """Convert an OpenAI/Grok reply back into canonical Gemini ``{role: 'model', parts}`` form."""
    parts: list[dict[str, Any]] = []
    if text:
        parts.append({"text": text})
    for tc in tool_calls:
        parts.append({"function_call": {"name": tc.name, "args": tc.args}})
    return {"role": "model", "parts": parts} if parts else None


# ---------- Provider Adapter Base & Implementations ----------


class LLMProvider(ABC):
    name: str
    env_key: str

    @abstractmethod
    def is_configured(self) -> bool:
        """Return True if the provider has credentials configured in the environment."""

    @abstractmethod
    def model_name(self) -> str:
        """Return the configured model name for this provider."""

    @abstractmethod
    async def generate(
        self,
        contents: list[dict[str, Any]],
        system_instruction: str,
        tool_declarations: list[dict[str, Any]],
        timeout_seconds: float,
    ) -> LLMResponse:
        """Execute a single attempt against this provider and return a normalized LLMResponse."""


class GeminiProvider(LLMProvider):
    """Primary provider adapter wrapping the official google-genai SDK (lazy import)."""

    name = "Gemini"
    env_key = "GEMINI_API_KEY"

    def is_configured(self) -> bool:
        return bool(os.environ.get(self.env_key, "").strip())

    def model_name(self) -> str:
        return os.environ.get("GEMINI_MODEL", DEFAULT_GEMINI_MODEL).strip() or DEFAULT_GEMINI_MODEL

    async def generate(
        self,
        contents: list[dict[str, Any]],
        system_instruction: str,
        tool_declarations: list[dict[str, Any]],
        timeout_seconds: float,
    ) -> LLMResponse:
        """Stream one Gemini generation request and normalize text/tool calls/tokens.

        Uses lazy SDK imports so missing optional packages or cold startups stay
        fast, enforces ``llm_rpm_limiter`` pacing, preserves raw parts (including
        thought signatures), and wraps any error through ``classify_provider_error``.
        """
        api_key = os.environ.get(self.env_key, "").strip()
        if not api_key:
            raise ProviderError(
                self.name, "unconfigured", f"{self.env_key} is not configured", retryable=True
            )

        await llm_rpm_limiter.acquire()
        started = time.perf_counter()
        model = self.model_name()

        from google import genai
        from google.genai import types

        client = genai.Client(api_key=api_key)
        func_decls = [
            types.FunctionDeclaration(
                name=decl["name"],
                description=decl.get("description", ""),
                parameters_json_schema=_clean_json_schema(decl.get("parameters")),
            )
            for decl in tool_declarations
        ]
        config = types.GenerateContentConfig(
            system_instruction=system_instruction,
            tools=[types.Tool(function_declarations=func_decls)] if func_decls else None,
        )
        typed_contents = [
            types.Content.model_validate(item) for item in contents if isinstance(item, dict)
        ]

        async def _invoke() -> LLMResponse:
            text_parts: list[str] = []
            tool_calls: list[ToolCallSpec] = []
            raw_parts: list[dict[str, Any]] = []
            in_tokens = 0
            out_tokens = 0

            stream = await client.aio.models.generate_content_stream(
                model=model,
                contents=typed_contents,
                config=config,
            )
            async for chunk in stream:
                usage = getattr(chunk, "usage_metadata", None)
                if usage is not None:
                    in_tokens = max(in_tokens, int(getattr(usage, "prompt_token_count", 0) or 0))
                    out_tokens = max(
                        out_tokens, int(getattr(usage, "candidates_token_count", 0) or 0)
                    )
                candidates = getattr(chunk, "candidates", None) or []
                if not candidates:
                    continue
                content = getattr(candidates[0], "content", None)
                parts = getattr(content, "parts", None) or []
                for part in parts:
                    raw_parts.append(part.model_dump(exclude_none=True))
                    p_text = getattr(part, "text", None)
                    if p_text and not getattr(part, "thought", False):
                        text_parts.append(p_text)
                    fc = getattr(part, "function_call", None)
                    if fc is not None:
                        tool_calls.append(
                            ToolCallSpec(
                                name=str(getattr(fc, "name", "")),
                                args=dict(getattr(fc, "args", None) or {}),
                            )
                        )

            latency_ms = int((time.perf_counter() - started) * 1000)
            return LLMResponse(
                text="".join(text_parts),
                tool_calls=tool_calls,
                input_tokens=in_tokens,
                output_tokens=out_tokens,
                raw_model_content={"role": "model", "parts": raw_parts} if raw_parts else None,
                provider=self.name,
                model=model,
                latency_ms=latency_ms,
            )

        try:
            return await asyncio.wait_for(_invoke(), timeout=timeout_seconds)
        except Exception as exc:
            raise classify_provider_error(exc, self.name) from exc


class _OpenAICompatibleProvider(LLMProvider):
    """Shared adapter for OpenAI-compatible Chat Completions APIs (OpenAI & xAI Grok)."""

    base_url: str | None = None
    model_env_key: str
    default_model: str

    def is_configured(self) -> bool:
        return bool(os.environ.get(self.env_key, "").strip())

    def model_name(self) -> str:
        return os.environ.get(self.model_env_key, self.default_model).strip() or self.default_model

    async def generate(
        self,
        contents: list[dict[str, Any]],
        system_instruction: str,
        tool_declarations: list[dict[str, Any]],
        timeout_seconds: float,
    ) -> LLMResponse:
        """Stream one OpenAI-compatible Chat Completions request (OpenAI or xAI Grok).

        Sets ``max_retries=0`` so the gateway—not the SDK—owns retry and fallback
        order. Reassembles streamed tool-call argument chunks by index and
        normalizes the reply back into canonical Gemini-dict format.
        """
        api_key = os.environ.get(self.env_key, "").strip()
        if not api_key:
            raise ProviderError(
                self.name, "unconfigured", f"{self.env_key} is not configured", retryable=True
            )

        started = time.perf_counter()
        model = self.model_name()
        messages = _gemini_history_to_openai_messages(contents, system_instruction)
        tools = _tool_decls_to_openai_tools(tool_declarations) if tool_declarations else None

        from openai import AsyncOpenAI

        kwargs: dict[str, Any] = {
            "api_key": api_key,
            "timeout": timeout_seconds,
            "max_retries": 0,  # Controlled single attempt per provider inside the gateway
        }
        if self.base_url:
            kwargs["base_url"] = self.base_url

        client = AsyncOpenAI(**kwargs)
        try:
            req_kwargs: dict[str, Any] = {
                "model": model,
                "messages": messages,
                "stream": True,
                "stream_options": {"include_usage": True},
            }
            if tools:
                req_kwargs["tools"] = tools
                # OpenAI GPT-6 reasoning models require reasoning_effort="none" for Chat Completions tool calling
                if self.name == "OpenAI" and model.lower().startswith("gpt-6"):
                    req_kwargs["reasoning_effort"] = "none"

            async def _invoke() -> LLMResponse:
                text_parts: list[str] = []
                tool_buf: dict[int, dict[str, str]] = {}
                in_tokens = 0
                out_tokens = 0

                stream = await client.chat.completions.create(**req_kwargs)
                async for chunk in stream:
                    usage = getattr(chunk, "usage", None)
                    if usage is not None:
                        in_tokens = max(in_tokens, int(getattr(usage, "prompt_tokens", 0) or 0))
                        out_tokens = max(
                            out_tokens, int(getattr(usage, "completion_tokens", 0) or 0)
                        )
                    choices = getattr(chunk, "choices", None) or []
                    if not choices:
                        continue
                    delta = getattr(choices[0], "delta", None)
                    if delta is None:
                        continue
                    if getattr(delta, "content", None):
                        text_parts.append(str(delta.content))
                    tc_deltas = getattr(delta, "tool_calls", None) or []
                    for tc in tc_deltas:
                        idx = int(getattr(tc, "index", 0) or 0)
                        entry = tool_buf.setdefault(idx, {"name": "", "arguments": ""})
                        fn = getattr(tc, "function", None)
                        if fn is not None:
                            if getattr(fn, "name", None):
                                entry["name"] += str(fn.name)
                            if getattr(fn, "arguments", None):
                                entry["arguments"] += str(fn.arguments)

                tool_calls: list[ToolCallSpec] = []
                for idx in sorted(tool_buf.keys()):
                    entry = tool_buf[idx]
                    if not entry["name"]:
                        continue
                    parsed_args: dict[str, Any] = {}
                    raw_args = entry["arguments"].strip()
                    if raw_args:
                        try:
                            loaded = json.loads(raw_args)
                            if isinstance(loaded, dict):
                                parsed_args = loaded
                        except json.JSONDecodeError:
                            parsed_args = {}
                    tool_calls.append(ToolCallSpec(name=entry["name"], args=parsed_args))

                text = "".join(text_parts)
                latency_ms = int((time.perf_counter() - started) * 1000)
                return LLMResponse(
                    text=text,
                    tool_calls=tool_calls,
                    input_tokens=in_tokens,
                    output_tokens=out_tokens,
                    raw_model_content=_build_canonical_model_content(text, tool_calls),
                    provider=self.name,
                    model=model,
                    latency_ms=latency_ms,
                )

            return await asyncio.wait_for(_invoke(), timeout=timeout_seconds)
        except Exception as exc:
            raise classify_provider_error(exc, self.name) from exc
        finally:
            await client.close()


class OpenAIProvider(_OpenAICompatibleProvider):
    """First fallback provider adapter wrapping the official openai SDK."""

    name = "OpenAI"
    env_key = "OPENAI_API_KEY"
    model_env_key = "OPENAI_MODEL"
    default_model = DEFAULT_OPENAI_MODEL
    base_url = None


class GrokProvider(_OpenAICompatibleProvider):
    """Second fallback provider adapter targeting xAI's OpenAI-compatible API."""

    name = "Grok"
    env_key = "XAI_API_KEY"
    model_env_key = "GROK_MODEL"
    default_model = DEFAULT_GROK_MODEL
    base_url = XAI_BASE_URL


# ---------- Centralized Fallback Gateway ----------


class LLMFallbackGateway:
    """Sequential multi-provider gateway enforcing strict priority: Gemini -> OpenAI -> Grok."""

    def __init__(
        self,
        providers: Sequence[LLMProvider] | None = None,
        timeout_seconds: float | None = None,
    ) -> None:
        self._providers: tuple[LLMProvider, ...] = tuple(
            providers
            if providers is not None
            else (GeminiProvider(), OpenAIProvider(), GrokProvider())
        )
        self._timeout_override = timeout_seconds

    @property
    def providers(self) -> tuple[LLMProvider, ...]:
        return self._providers

    def _timeout(self) -> float:
        return (
            self._timeout_override
            if self._timeout_override is not None
            else _get_timeout_seconds()
        )

    async def generate(
        self,
        contents: list[dict[str, Any]],
        system_instruction: str,
        tool_declarations: list[dict[str, Any]],
    ) -> LLMResponse:
        """Attempt configured providers sequentially in priority order: Gemini -> OpenAI -> Grok.

        Execution flow:
            1. Validate input structure (non-retryable ``LLMClientError`` if bad).
            2. Skip any provider whose API key env var is empty.
            3. Attempt each configured provider at most once with ``timeout``.
            4. Abort immediately on non-retryable client errors; continue to
               the next provider on retryable failures (quota, 429, 5xx, timeout,
               network, or auth/config errors).
            5. Return the first successful normalized ``LLMResponse`` with
               ``provider``, ``model``, ``latency_ms``, and ``fallback_attempts``
               populated—or raise ``LLMQuotaError`` / ``LLMUnavailableError``.

        Logging invariant:
            Never logs API keys, authorization headers, user prompts, or chat history.
        """
        if not isinstance(contents, list) or not isinstance(tool_declarations, list):
            raise LLMClientError("Invalid LLM request structure: contents and tools must be lists.")

        timeout = self._timeout()
        errors: list[ProviderError] = []
        attempted = 0

        for idx, provider in enumerate(self._providers):
            if not provider.is_configured():
                logger.info(
                    "[LLM Gateway] Skipping provider: %s (%s not configured)",
                    provider.name,
                    provider.env_key,
                )
                continue

            if attempted > 0:
                logger.warning("[LLM Gateway] Falling back to %s", provider.name)

            attempted += 1
            model = provider.model_name()
            logger.info(
                "[LLM Gateway] Attempting provider: %s (model=%s)",
                provider.name,
                model,
            )

            started = time.perf_counter()
            try:
                resp = await provider.generate(
                    contents=contents,
                    system_instruction=system_instruction,
                    tool_declarations=tool_declarations,
                    timeout_seconds=timeout,
                )
            except Exception as exc:
                pe = classify_provider_error(exc, provider.name)
                if not pe.retryable:
                    logger.warning(
                        "[LLM Gateway] Non-retryable client error on %s (%s): %s",
                        provider.name,
                        pe.kind,
                        pe.message,
                    )
                    raise LLMClientError(pe.message) from exc

                if pe.kind == "auth":
                    logger.error(
                        "[LLM Gateway] %s failed (auth/config): %s",
                        provider.name,
                        pe.message,
                    )
                else:
                    logger.warning(
                        "[LLM Gateway] %s failed (%s): %s",
                        provider.name,
                        pe.kind,
                        pe.message,
                    )
                errors.append(pe)
                continue

            latency_ms = resp.latency_ms or int((time.perf_counter() - started) * 1000)
            fallback_attempts = attempted - 1
            resp.provider = resp.provider or provider.name
            resp.model = resp.model or model
            resp.latency_ms = latency_ms
            resp.fallback_attempts = fallback_attempts

            logger.info(
                "[LLM Gateway] Request successfully completed using %s "
                "(model=%s, latency_ms=%d, input_tokens=%d, output_tokens=%d, fallback_attempts=%d)",
                resp.provider,
                resp.model,
                latency_ms,
                resp.input_tokens,
                resp.output_tokens,
                fallback_attempts,
            )
            return resp

        if attempted == 0:
            logger.error("[LLM Gateway] No LLM providers are configured")
            raise LLMUnavailableError(
                "No AI provider is configured right now. You can still browse and order from the menu."
            )

        summary = ", ".join(f"{e.provider} ({e.kind})" for e in errors)
        logger.error("[LLM Gateway] All providers failed: %s", summary)

        if errors and all(e.kind in ("quota", "rate_limit") for e in errors):
            raise LLMQuotaError(
                "AI service quota or rate limits are temporarily exhausted across all configured providers. "
                "You can still browse and order from the menu."
            )

        raise LLMUnavailableError(
            "AI assistants are temporarily unavailable. Please try again shortly, "
            "or browse and order directly from the menu."
        )


llm_gateway = LLMFallbackGateway()


async def call_llm(
    contents: list[dict[str, Any]],
    system_instruction: str,
    tool_declarations: list[dict[str, Any]],
) -> LLMResponse:
    """Default centralized entrypoint invoking Gemini -> OpenAI -> Grok."""
    return await llm_gateway.generate(contents, system_instruction, tool_declarations)
