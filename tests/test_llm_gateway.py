"""Unit and integration tests for backend.llm_gateway (Gemini -> OpenAI -> Grok).
All provider calls are mocked; zero external network requests or API credits are used.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import pytest

from backend import agent
from backend.llm_gateway import (
    DEFAULT_GEMINI_MODEL,
    DEFAULT_GROK_MODEL,
    DEFAULT_OPENAI_MODEL,
    LLMClientError,
    LLMFallbackGateway,
    LLMProvider,
    LLMQuotaError,
    LLMResponse,
    LLMUnavailableError,
    ProviderError,
    ToolCallSpec,
    _gemini_history_to_openai_messages,
    _scrub_secrets,
    _tool_decls_to_openai_tools,
    classify_provider_error,
)


class _FakeProvider(LLMProvider):
    def __init__(
        self,
        name: str,
        env_key: str,
        model: str,
        *,
        configured: bool = True,
        result: LLMResponse | None = None,
        error: Exception | None = None,
        delay: float = 0.0,
        calls_log: list[str] | None = None,
    ) -> None:
        self.name = name
        self.env_key = env_key
        self._model = model
        self._configured = configured
        self._result = result
        self._error = error
        self._delay = delay
        self.call_count = 0
        self.calls_log = calls_log if calls_log is not None else []

    def is_configured(self) -> bool:
        return self._configured

    def model_name(self) -> str:
        return self._model

    async def generate(
        self,
        contents: list[dict[str, Any]],
        system_instruction: str,
        tool_declarations: list[dict[str, Any]],
        timeout_seconds: float,
    ) -> LLMResponse:
        self.call_count += 1
        self.calls_log.append(self.name)
        if self._delay:
            await asyncio.wait_for(asyncio.sleep(self._delay), timeout=timeout_seconds)
        if self._error is not None:
            raise self._error
        assert self._result is not None
        return self._result


class _StatusError(Exception):
    def __init__(self, msg: str, status_code: int) -> None:
        super().__init__(msg)
        self.status_code = status_code


def _sample_args():
    return (
        [{"role": "user", "parts": [{"text": "find veg dosa"}]}],
        "You are Genie.",
        [{"name": "search_restaurants", "description": "Search", "parameters": {"type": "object", "properties": {}}}],
    )


# ---------- Required 10 Scenarios ----------


def test_1_gemini_success_no_fallback() -> None:
    order: list[str] = []
    gemini = _FakeProvider("Gemini", "GEMINI_API_KEY", DEFAULT_GEMINI_MODEL, result=LLMResponse(text="From Gemini", input_tokens=10, output_tokens=5), calls_log=order)
    openai = _FakeProvider("OpenAI", "OPENAI_API_KEY", DEFAULT_OPENAI_MODEL, result=LLMResponse(text="From OpenAI"), calls_log=order)
    grok = _FakeProvider("Grok", "XAI_API_KEY", DEFAULT_GROK_MODEL, result=LLMResponse(text="From Grok"), calls_log=order)

    gw = LLMFallbackGateway(providers=[gemini, openai, grok])
    resp = asyncio.run(gw.generate(*_sample_args()))

    assert resp.text == "From Gemini"
    assert resp.provider == "Gemini"
    assert resp.fallback_attempts == 0
    assert order == ["Gemini"]
    assert gemini.call_count == 1
    assert openai.call_count == 0
    assert grok.call_count == 0


def test_2_gemini_quota_exhaustion_falls_back_to_openai(caplog: pytest.LogCaptureFixture) -> None:
    order: list[str] = []
    gemini = _FakeProvider("Gemini", "GEMINI_API_KEY", DEFAULT_GEMINI_MODEL, error=_StatusError("RESOURCE_EXHAUSTED quota exceeded", 429), calls_log=order)
    openai = _FakeProvider("OpenAI", "OPENAI_API_KEY", DEFAULT_OPENAI_MODEL, result=LLMResponse(text="From OpenAI", input_tokens=20, output_tokens=8), calls_log=order)
    grok = _FakeProvider("Grok", "XAI_API_KEY", DEFAULT_GROK_MODEL, result=LLMResponse(text="From Grok"), calls_log=order)

    gw = LLMFallbackGateway(providers=[gemini, openai, grok])
    with caplog.at_level(logging.INFO, logger="twiggy.llm_gateway"):
        resp = asyncio.run(gw.generate(*_sample_args()))

    assert resp.text == "From OpenAI"
    assert resp.provider == "OpenAI"
    assert resp.fallback_attempts == 1
    assert order == ["Gemini", "OpenAI"]
    assert grok.call_count == 0
    assert "Falling back to OpenAI" in caplog.text


def test_3_gemini_and_openai_fail_falls_back_to_grok() -> None:
    order: list[str] = []
    gemini = _FakeProvider("Gemini", "GEMINI_API_KEY", DEFAULT_GEMINI_MODEL, error=_StatusError("rate limit exceeded", 429), calls_log=order)
    openai = _FakeProvider("OpenAI", "OPENAI_API_KEY", DEFAULT_OPENAI_MODEL, error=_StatusError("service unavailable", 503), calls_log=order)
    grok = _FakeProvider("Grok", "XAI_API_KEY", DEFAULT_GROK_MODEL, result=LLMResponse(text="From Grok", input_tokens=15, output_tokens=7), calls_log=order)

    gw = LLMFallbackGateway(providers=[gemini, openai, grok])
    resp = asyncio.run(gw.generate(*_sample_args()))

    assert resp.text == "From Grok"
    assert resp.provider == "Grok"
    assert resp.fallback_attempts == 2
    assert order == ["Gemini", "OpenAI", "Grok"]


def test_4_all_providers_fail_graceful_error(caplog: pytest.LogCaptureFixture) -> None:
    order: list[str] = []
    gemini = _FakeProvider("Gemini", "GEMINI_API_KEY", DEFAULT_GEMINI_MODEL, error=_StatusError("500 internal", 500), calls_log=order)
    openai = _FakeProvider("OpenAI", "OPENAI_API_KEY", DEFAULT_OPENAI_MODEL, error=_StatusError("502 bad gateway", 502), calls_log=order)
    grok = _FakeProvider("Grok", "XAI_API_KEY", DEFAULT_GROK_MODEL, error=ConnectionError("network unreachable"), calls_log=order)

    gw = LLMFallbackGateway(providers=[gemini, openai, grok])
    with caplog.at_level(logging.ERROR, logger="twiggy.llm_gateway"):
        with pytest.raises(LLMUnavailableError):
            asyncio.run(gw.generate(*_sample_args()))

    assert order == ["Gemini", "OpenAI", "Grok"]
    assert "All providers failed" in caplog.text

    # When ALL providers fail strictly on quota/429 -> LLMQuotaError
    q1 = _FakeProvider("Gemini", "GEMINI_API_KEY", DEFAULT_GEMINI_MODEL, error=_StatusError("quota", 429))
    q2 = _FakeProvider("OpenAI", "OPENAI_API_KEY", DEFAULT_OPENAI_MODEL, error=_StatusError("insufficient_quota", 429))
    q3 = _FakeProvider("Grok", "XAI_API_KEY", DEFAULT_GROK_MODEL, error=_StatusError("rate limit", 429))
    with pytest.raises(LLMQuotaError):
        asyncio.run(LLMFallbackGateway(providers=[q1, q2, q3]).generate(*_sample_args()))


def test_5_gemini_timeout_falls_back_to_openai() -> None:
    order: list[str] = []
    gemini = _FakeProvider("Gemini", "GEMINI_API_KEY", DEFAULT_GEMINI_MODEL, delay=0.5, result=LLMResponse(text="Too slow"), calls_log=order)
    openai = _FakeProvider("OpenAI", "OPENAI_API_KEY", DEFAULT_OPENAI_MODEL, result=LLMResponse(text="Fast OpenAI"), calls_log=order)
    grok = _FakeProvider("Grok", "XAI_API_KEY", DEFAULT_GROK_MODEL, result=LLMResponse(text="Grok"), calls_log=order)

    gw = LLMFallbackGateway(providers=[gemini, openai, grok], timeout_seconds=0.05)
    resp = asyncio.run(gw.generate(*_sample_args()))

    assert resp.text == "Fast OpenAI"
    assert order == ["Gemini", "OpenAI"]


def test_6_missing_openai_credentials_skips_to_grok() -> None:
    order: list[str] = []
    gemini = _FakeProvider("Gemini", "GEMINI_API_KEY", DEFAULT_GEMINI_MODEL, error=_StatusError("unavailable", 503), calls_log=order)
    openai = _FakeProvider("OpenAI", "OPENAI_API_KEY", DEFAULT_OPENAI_MODEL, configured=False, result=LLMResponse(text="OpenAI"), calls_log=order)
    grok = _FakeProvider("Grok", "XAI_API_KEY", DEFAULT_GROK_MODEL, result=LLMResponse(text="Grok wins"), calls_log=order)

    gw = LLMFallbackGateway(providers=[gemini, openai, grok])
    resp = asyncio.run(gw.generate(*_sample_args()))

    assert resp.text == "Grok wins"
    assert order == ["Gemini", "Grok"]
    assert openai.call_count == 0


def test_7_missing_grok_credentials_skips_cleanly() -> None:
    order: list[str] = []
    gemini = _FakeProvider("Gemini", "GEMINI_API_KEY", DEFAULT_GEMINI_MODEL, error=_StatusError("unavailable", 503), calls_log=order)
    openai = _FakeProvider("OpenAI", "OPENAI_API_KEY", DEFAULT_OPENAI_MODEL, error=_StatusError("gateway timeout", 504), calls_log=order)
    grok = _FakeProvider("Grok", "XAI_API_KEY", DEFAULT_GROK_MODEL, configured=False, result=LLMResponse(text="Grok"), calls_log=order)

    gw = LLMFallbackGateway(providers=[gemini, openai, grok])
    with pytest.raises(LLMUnavailableError):
        asyncio.run(gw.generate(*_sample_args()))

    assert order == ["Gemini", "OpenAI"]
    assert grok.call_count == 0


def test_8_invalid_application_input_no_fallback() -> None:
    order: list[str] = []
    gemini = _FakeProvider("Gemini", "GEMINI_API_KEY", DEFAULT_GEMINI_MODEL, error=_StatusError("malformed prompt", 400), calls_log=order)
    openai = _FakeProvider("OpenAI", "OPENAI_API_KEY", DEFAULT_OPENAI_MODEL, result=LLMResponse(text="Should not run"), calls_log=order)
    grok = _FakeProvider("Grok", "XAI_API_KEY", DEFAULT_GROK_MODEL, result=LLMResponse(text="Should not run"), calls_log=order)

    gw = LLMFallbackGateway(providers=[gemini, openai, grok])
    with pytest.raises(LLMClientError):
        asyncio.run(gw.generate(*_sample_args()))

    assert order == ["Gemini"]
    assert openai.call_count == 0
    assert grok.call_count == 0

    # Structural validation before any provider call
    with pytest.raises(LLMClientError):
        asyncio.run(gw.generate("not-a-list", "sys", []))  # type: ignore[arg-type]


def test_9_provider_priority_always_starts_with_gemini() -> None:
    order: list[str] = []
    gemini = _FakeProvider("Gemini", "GEMINI_API_KEY", DEFAULT_GEMINI_MODEL, result=LLMResponse(text="ok"), calls_log=order)
    openai = _FakeProvider("OpenAI", "OPENAI_API_KEY", DEFAULT_OPENAI_MODEL, result=LLMResponse(text="ok"), calls_log=order)
    grok = _FakeProvider("Grok", "XAI_API_KEY", DEFAULT_GROK_MODEL, result=LLMResponse(text="ok"), calls_log=order)

    gw = LLMFallbackGateway(providers=[gemini, openai, grok])

    # First call fails Gemini -> falls back to OpenAI
    gemini._error = _StatusError("429", 429)
    r1 = asyncio.run(gw.generate(*_sample_args()))
    assert r1.provider == "OpenAI"

    # Next request MUST attempt Gemini first again!
    gemini._error = None
    r2 = asyncio.run(gw.generate(*_sample_args()))
    assert r2.provider == "Gemini"
    assert order == ["Gemini", "OpenAI", "Gemini"]


def test_10_no_duplicate_requests_per_provider() -> None:
    gemini = _FakeProvider("Gemini", "GEMINI_API_KEY", DEFAULT_GEMINI_MODEL, error=_StatusError("invalid key", 401))
    openai = _FakeProvider("OpenAI", "OPENAI_API_KEY", DEFAULT_OPENAI_MODEL, error=_StatusError("forbidden", 403))
    grok = _FakeProvider("Grok", "XAI_API_KEY", DEFAULT_GROK_MODEL, result=LLMResponse(text="ok"))

    gw = LLMFallbackGateway(providers=[gemini, openai, grok])
    resp = asyncio.run(gw.generate(*_sample_args()))

    assert resp.provider == "Grok"
    assert gemini.call_count == 1
    assert openai.call_count == 1
    assert grok.call_count == 1


# ---------- Format Conversion, Classification & Secret Scrubbing ----------


def test_classify_error_matrix_and_secret_scrubbing() -> None:
    assert classify_provider_error(_StatusError("AIzaSyFakeSecretKey1234567890", 401), "Gemini").kind == "auth"
    assert classify_provider_error(_StatusError("sk-FakeSecretKey1234567890", 403), "OpenAI").retryable is True
    assert classify_provider_error(_StatusError("xai-FakeSecretKey1234567890", 429), "Grok").kind == "rate_limit"
    assert classify_provider_error(_StatusError("bad payload", 422), "OpenAI").retryable is False
    assert classify_provider_error(ValueError("bad input"), "Gemini").retryable is False

    scrubbed = _scrub_secrets("Failed with Bearer abc.def.ghi and AIzaSy1234567890abcdef and sk-abcdef123456")
    assert "AIzaSy" not in scrubbed
    assert "sk-abcdef" not in scrubbed
    assert "abc.def.ghi" not in scrubbed
    assert "[REDACTED]" in scrubbed


def test_history_and_tool_schema_conversion_for_openai_and_grok() -> None:
    history = [
        {"role": "user", "parts": [{"text": "find dosa"}]},
        {
            "role": "model",
            "parts": [
                {"thought": True, "text": "internal thought"},
                {"function_call": {"name": "search_restaurants", "args": {"query": "dosa"}}},
            ],
        },
        {
            "role": "user",
            "parts": [
                {"function_response": {"name": "search_restaurants", "response": {"ok": True, "data": "<tool_data/>"}}}
            ],
        },
    ]
    msgs = _gemini_history_to_openai_messages(history, "Be safe.")
    assert msgs[0] == {"role": "system", "content": "Be safe."}
    assert msgs[1] == {"role": "user", "content": "find dosa"}
    assert msgs[2]["role"] == "assistant"
    assert msgs[2]["tool_calls"][0]["function"]["name"] == "search_restaurants"
    assert msgs[3]["role"] == "tool"
    assert msgs[3]["tool_call_id"] == msgs[2]["tool_calls"][0]["id"]

    tools = _tool_decls_to_openai_tools(
        [{"name": "search_restaurants", "description": "desc", "parameters": {"$schema": "x", "title": "y", "type": "object"}}]
    )
    assert tools[0]["function"]["parameters"] == {"type": "object"}


def test_default_gateway_provider_order_and_agent_reexports() -> None:
    from backend.llm_gateway import XAI_BASE_URL, llm_gateway

    assert [p.name for p in llm_gateway.providers] == ["Gemini", "OpenAI", "Grok"]
    assert XAI_BASE_URL == "https://api.grok.com/v1"
    # Backward-compatible re-exports in backend.agent
    assert agent.call_gemini is agent.call_llm
    assert agent.LLMQuotaError is LLMQuotaError
    assert agent.LLMUnavailableError is LLMUnavailableError
    assert agent.LLMClientError is LLMClientError


def test_agent_sse_contract_across_all_fallback_paths(
    live_server: str, test_db_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify agent.stream_agent_turn SSE contract stays intact through gateway fallback paths."""
    import json
    import httpx2
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    eng = create_engine(
        f"sqlite:///{test_db_path.as_posix()}",
        future=True,
        connect_args={"check_same_thread": False, "timeout": 15},
    )
    sl = sessionmaker(bind=eng, autoflush=False, autocommit=False, expire_on_commit=False)
    monkeypatch.setattr(agent, "SessionLocal", sl)
    monkeypatch.setenv("INTERNAL_MCP_URL", f"{live_server}/mcp")

    def _parse(chunks: list[str]) -> list[tuple[str, dict[str, Any]]]:
        out: list[tuple[str, dict[str, Any]]] = []
        for chunk in chunks:
            ev, data = "message", ""
            for line in chunk.strip().splitlines():
                if line.startswith("event: "):
                    ev = line[7:].strip()
                elif line.startswith("data: "):
                    data = line[6:].strip()
            if data:
                out.append((ev, json.loads(data)))
        return out

    async def _run(gw: LLMFallbackGateway, uinfo: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
        chunks: list[str] = []
        async for ch in agent.stream_agent_turn(
            user_id=uinfo["user_id"],
            user_token=uinfo["token"],
            message="hi",
            session_id=None,
            llm_caller=gw.generate,
        ):
            chunks.append(ch)
        return _parse(chunks)

    try:
        uinfo = httpx2.post(
            f"{live_server}/api/eval/token",
            json={"city": "Bengaluru", "diet": "veg", "allergens": []},
            timeout=15.0,
        ).json()

        # 1) Gemini success -> no fallback
        g1 = _FakeProvider("Gemini", "GEMINI_API_KEY", DEFAULT_GEMINI_MODEL, result=LLMResponse(text="Hi from Gemini"))
        o1 = _FakeProvider("OpenAI", "OPENAI_API_KEY", DEFAULT_OPENAI_MODEL, result=LLMResponse(text="Hi from OpenAI"))
        x1 = _FakeProvider("Grok", "XAI_API_KEY", DEFAULT_GROK_MODEL, result=LLMResponse(text="Hi from Grok"))
        ev1 = asyncio.run(_run(LLMFallbackGateway([g1, o1, x1]), uinfo))
        assert any(n == "text" and d["delta"] == "Hi from Gemini" for n, d in ev1)
        assert ev1[-1][0] == "done"
        assert o1.call_count == 0 and x1.call_count == 0

        # 2) Gemini fail -> OpenAI success
        g2 = _FakeProvider("Gemini", "GEMINI_API_KEY", DEFAULT_GEMINI_MODEL, error=_StatusError("quota", 429))
        o2 = _FakeProvider("OpenAI", "OPENAI_API_KEY", DEFAULT_OPENAI_MODEL, result=LLMResponse(text="Hi from OpenAI"))
        x2 = _FakeProvider("Grok", "XAI_API_KEY", DEFAULT_GROK_MODEL, result=LLMResponse(text="Hi from Grok"))
        ev2 = asyncio.run(_run(LLMFallbackGateway([g2, o2, x2]), uinfo))
        assert any(n == "text" and d["delta"] == "Hi from OpenAI" for n, d in ev2)
        assert ev2[-1][0] == "done"
        assert x2.call_count == 0

        # 3) Gemini fail -> OpenAI fail -> Grok success
        g3 = _FakeProvider("Gemini", "GEMINI_API_KEY", DEFAULT_GEMINI_MODEL, error=_StatusError("503", 503))
        o3 = _FakeProvider("OpenAI", "OPENAI_API_KEY", DEFAULT_OPENAI_MODEL, error=TimeoutError("timed out"))
        x3 = _FakeProvider("Grok", "XAI_API_KEY", DEFAULT_GROK_MODEL, result=LLMResponse(text="Hi from Grok"))
        ev3 = asyncio.run(_run(LLMFallbackGateway([g3, o3, x3]), uinfo))
        assert any(n == "text" and d["delta"] == "Hi from Grok" for n, d in ev3)
        assert ev3[-1][0] == "done"

        # 4) All providers fail -> graceful SSE error + done
        g4 = _FakeProvider("Gemini", "GEMINI_API_KEY", DEFAULT_GEMINI_MODEL, error=_StatusError("500", 500))
        o4 = _FakeProvider("OpenAI", "OPENAI_API_KEY", DEFAULT_OPENAI_MODEL, error=_StatusError("502", 502))
        x4 = _FakeProvider("Grok", "XAI_API_KEY", DEFAULT_GROK_MODEL, error=ConnectionError("down"))
        ev4 = asyncio.run(_run(LLMFallbackGateway([g4, o4, x4]), uinfo))
        assert any(n == "error" and d["code"] == "AI_UNAVAILABLE" for n, d in ev4)
        assert ev4[-1][0] == "done"
    finally:
        eng.dispose()
