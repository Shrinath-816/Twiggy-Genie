# Twiggy Genie — Technical Architecture

This document describes the **actual implemented architecture** in this repository.

---

## A. High-Level Architecture

```mermaid
flowchart LR
    Browser["React 19 SPA (Vercel Hobby)\nChat · Browse · Cart · Account · Voice · Dark Mode"]
    ExtMCP["External MCP Clients\nInspector · Cursor · Claude Desktop"]

    subgraph Render["Render Free — Single FastAPI Process (Python 3.12.13)"]
        REST["/api/* REST + SSE\nbackend/main.py"]
        Agent["Genie Agent Loop\nbackend/agent.py\n(hand-written, no framework)"]
        GW["LLM Fallback Gateway\nbackend/llm_gateway.py\n(Gemini -> OpenAI -> Grok)"]
        MCP["/mcp Streamable HTTP\nbackend/mcp_server.py\n(mcp==2.4.0, 10 tools)"]
        Sec["Auth & TokenVerifier\nbackend/security.py"]
        Comm["Commerce Layer\nbackend/commerce.py\n(single choke point)"]
        Guard["Guardrails & Sanitiser\nbackend/guardrails.py"]
    end

    Gemini["Google Gemini API\n(Primary · Priority 1)"]
    OpenAI["OpenAI API\n(Fallback 1 · Priority 2)"]
    Grok["xAI Grok API\n(Fallback 2 · Priority 3)"]
    DB[("Neon Postgres Free\n(SQLite locally & tests)")]

    Browser -- "HTTPS + Bearer\nCORS exact-origin" --> REST
    Browser -- "fetch SSE + Bearer" --> Agent
    ExtMCP -- "Streamable HTTP + Bearer" --> MCP
    Agent -- "MCP client (user token)\nhttp://127.0.0.1:$PORT/mcp" --> MCP
    Agent -- "call_llm()" --> GW
    GW -- "1. Primary" --> Gemini
    GW -- "2. Fallback" --> OpenAI
    GW -- "3. Fallback" --> Grok
    REST --> Sec
    MCP --> Sec
    REST --> Comm
    MCP --> Comm
    Comm --> Guard
    Comm --> DB
```

**Design principle:** `backend/commerce.py` is the **only** business-logic layer. REST routes and MCP tools are thin wrappers, so every guardrail, ownership check, and confirmation invariant executes at one choke point.

---

## B. Request Execution Flow (`POST /api/chat` SSE)

```mermaid
sequenceDiagram
    participant U as User (Browser)
    participant API as FastAPI /api/chat
    participant A as backend/agent.py
    participant MCP as /mcp (Streamable HTTP)
    participant C as backend/commerce.py
    participant GW as backend/llm_gateway.py
    participant G as Gemini -> OpenAI -> Grok

    U->>API: POST /api/chat {message, session_id?} + Bearer
    API->>A: stream_agent_turn(user_id, user_token, message)
    A->>A: Load chat_sessions (verify user_id ownership)
    A->>A: extract_constraints (English/Hinglish, tighten-only)
    alt awaiting_confirmation AND is_affirmative(message)
        A->>MCP: call_tool("place_order", {confirmation_id, confirmed_total?})
        MCP->>C: place_order(db, user, ...)
        C-->>MCP: Order OR AMOUNT_CONFIRMATION_REQUIRED
        MCP-->>A: result (0 LLM calls)
        A-->>U: SSE tool_end(by="code"), order|text, done
    else normal turn
        A->>MCP: prefetch get_profile() & view_cart()
        A->>MCP: list_tools() (filters out place_order)
        loop max 6 iterations
            A->>GW: call_llm(history, system_prompt, tool_decls)
            GW->>G: Try Gemini -> OpenAI -> Grok (sequential, bounded)
            G-->>GW: Normalized LLMResponse (or graceful error)
            GW-->>A: text and/or function_calls
            A->>A: Code gates (strip user_id, block place_order, gate cancel_order, cap clarify=1, merge restrictions)
            A->>MCP: call_tool(name, merged_args)
            MCP->>C: domain function
            C-->>MCP: typed Pydantic result or CommerceError
            MCP-->>A: structured_content / ToolError
            A-->>U: SSE tool_start, tool_end, cart/preview/clarify/order
            Note over A: Stops immediately on clarify or preview_order
            Note over A: Wraps tool outputs in <tool_data nonce="...">
        end
        A->>A: Persist verbatim model Content (preserves thought signatures)
        A-->>U: SSE text, done (usage, latency_ms, est_cost_usd)
    end
```

---

## B2. Multi-Provider LLM Fallback Gateway (`backend/llm_gateway.py`)

`backend/agent.py` calls the centralized `call_llm()` entrypoint (`LLMFallbackGateway.generate()`) instead of invoking any provider SDK directly. This preserves the existing frontend and REST/SSE contracts completely.

```mermaid
flowchart TD
    Req["User Request -> /api/chat -> backend/agent.py"]
    GW["LLMFallbackGateway (backend/llm_gateway.py)"]
    Gem{"1. Gemini\n(GEMINI_API_KEY)"}
    OAI{"2. OpenAI\n(OPENAI_API_KEY)"}
    Grk{"3. Grok / xAI\n(XAI_API_KEY)"}
    Norm["Normalized LLMResponse\n(text, tool_calls, tokens, provider, latency_ms)"]
    Err["Graceful Error\n(LLMQuotaError / LLMUnavailableError)"]
    ClientErr["Non-Retryable LLMClientError\n(No Fallback)"]
    Flow["Existing Agent Loop & SSE Stream"]

    Req --> GW
    GW --> Gem
    Gem -- "Success" --> Norm
    Gem -- "400/422 / Validation" --> ClientErr
    Gem -- "Retryable Error / Unconfigured" --> OAI
    OAI -- "Success" --> Norm
    OAI -- "400/422 / Validation" --> ClientErr
    OAI -- "Retryable Error / Unconfigured" --> Grk
    Grk -- "Success" --> Norm
    Grk -- "400/422 / Validation" --> ClientErr
    Grk -- "Failure / Unconfigured" --> Err
    Norm --> Flow
```

### Provider Responsibility

| Provider | Adapter Class | Role | Priority | Default Model (Env Override) |
| --- | --- | --- | --- | --- |
| Google Gemini | `GeminiProvider` (`google-genai`) | Primary provider | 1 | `gemini-3.5-flash-lite` (`GEMINI_MODEL`) |
| OpenAI | `OpenAIProvider` (`openai`) | Fallback provider | 2 | `gpt-6-luna` (`OPENAI_MODEL`) |
| Grok (xAI) | `GrokProvider` (`openai`, `base_url=https://api.grok.com/v1`) | Secondary fallback | 3 | `grok-4.7` (`GROK_MODEL`) |

- **Missing credentials:** Unconfigured providers are logged and skipped without crashing startup or stalling requests.
- **Format normalization:** Canonical persisted history remains Gemini-style `Content` dicts (preserving Gemini 3 thought signatures). `_gemini_history_to_openai_messages()` and `_tool_decls_to_openai_tools()` translate seamlessly for OpenAI and Grok on mid-conversation fallback; `_build_canonical_model_content()` converts responses back so the next turn starts cleanly at Gemini again.
- **Bounded retries:** At most **1 attempt per configured provider** per request (`max_retries=0` on `AsyncOpenAI`), bounded by `LLM_TIMEOUT_SECONDS` (default `30s`), with no delay between providers.

### Failure Classification (`classify_provider_error`)

- **Triggers fallback (`retryable=True`):** HTTP `429` (rate limit / quota exhaustion / credits), HTTP `500`/`502`/`503`/`504` (server/service unavailable), timeouts (`asyncio.TimeoutError`, `APITimeoutError`), connection/network failures (`APIConnectionError`, `ConnectionError`, `OSError`), and HTTP `401`/`403` (logged at `ERROR` as auth/config failure; never retried on the same provider).
- **Does NOT trigger fallback (`retryable=False`):** Ordinary application/validation errors (`LLMClientError`, `ValueError`, `TypeError`, HTTP `400`/`422`), raised immediately as `LLMClientError`.

### Observability & Safe Logging

Every call logs through `twiggy.llm_gateway`:
- Which provider was attempted (and model name),
- Any skipped unconfigured provider or failure reason (`quota`, `rate_limit`, `timeout`, `server_error`, `connection`, `auth`),
- Fallback transitions (`Falling back to OpenAI` / `Grok`),
- Successful provider, execution latency (`latency_ms`), `fallback_attempts`, and token usage when returned by the provider.

`_scrub_secrets()` strips `Bearer ...`, `AIza...`, `sk-...`, and `xai-...` tokens before logging. User prompts, authorization headers, API keys, and full conversation histories are never logged.

---

## C. MCP Architecture (`backend/mcp_server.py`)

- **Why MCP?** Hidden evaluation tests drive `/mcp` directly using their own LLM, and users can connect Cursor, Claude Desktop, or MCP Inspector using personal bearer tokens.
- **Transport:** Official `mcp==2.4.0` Streamable HTTP with `stateless_http=True` and `json_response=True`, mounted at `/` after all `/api/*` routes so the endpoint is exactly `/mcp` (and RFC 9728 metadata is served at `/.well-known/oauth-protected-resource/mcp`).
- **Host Protection (HTTP 421):** `TransportSecuritySettings(enable_dns_rebinding_protection=True, allowed_hosts=...)` derives the allowed public host from `BASE_URL` plus `localhost:*` / `127.0.0.1:*`. Untrusted `Host` headers receive `421`.
- **Auth:** `TwiggyTokenVerifier` validates opaque SHA-256 bearer tokens against `api_tokens`, checking revocation (`revoked_at`), expiration (`expires_at`), and `resource_url`. Returns `AccessToken(subject=user_id, scopes=["twiggy"], resource=...)`.
- **10 Typed Tools** (Pydantic `input_schema` and `output_schema`; `user_id` is **never** a parameter):
  - Required (8): `search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order`, `place_order`, `track_order`, `cancel_order`
  - Extra (2): `update_cart_item`, `get_profile`
- **Why `place_order` is hidden from Genie's LLM:** Prompt instructions can be bypassed by injection or hallucination. By omitting `place_order` from `tool_decls` **and** hard-blocking it (`TOOL_BLOCKED`) in `agent.py`, only deterministic Python code can call `place_order` over MCP after a pure affirmative (`"yes"`, `"haan"`, `"theek hai"`, etc.; `"yes but..."` is rejected).

---

## D. Security Architecture

| Control | Implementation |
| --- | --- |
| **Authentication** | Opaque `secrets.token_urlsafe(32)` tokens; only SHA-256 hex digest stored in `api_tokens`. Argon2id password hashing (skipped for `is_eval` users with `password_hash=None`). |
| **Token Revocation & Expiry** | Soft revocation sets `api_tokens.revoked_at`; `resolve_user_from_token` rejects revoked and expired rows immediately (401). Plaintext token returned only once at creation; hashes never leave the backend. |
| **Cross-User Isolation** | Every query (`orders`, `order_previews`, `carts`, `api_tokens`, `chat_sessions`) scopes by `user_id` from the verified bearer token. Foreign IDs behave like nonexistent resources (404). |
| **Diet & Allergen Guardrails** | Pure functions in `guardrails.py` enforced at **4 points**: search (hide + count), add (reject), preview (reject), and place (recheck every line against stored preview restrictions AND each adder's *current* profile). |
| **Tighten-Only Restrictions** | Caller `diet` and `avoid_allergens` merge via `stricter_diet` / set union. Requests can never loosen profile restrictions; `order_previews` persists effective `diet`, `avoid_allergens`, and `max_total` so callers cannot drop them between preview and place. |
| **Confirmation & Double-Check** | `cnf_` + 192-bit random ID, user-bound, cart-bound (`cart_id` + `cart_version`), 10-min TTL, single-use atomic SQL `UPDATE ... WHERE status='active' AND expires_at > now` with `synchronize_session=False`. Above ₹2,000 or `default_budget`, `amount_challenged_at` is committed in its own transaction before raising `AMOUNT_CONFIRMATION_REQUIRED`, ensuring the second call succeeds only with matching `confirmed_total`. |
| **Concurrency** | Postgres uses `SELECT ... FOR UPDATE`; SQLite uses a process-local lock in `place_order` plus WAL + `busy_timeout=15000` to prevent `SHARED → RESERVED` deadlocks. |
| **Prompt-Injection Defence** | (1) Authority separation (safety reads typed columns only); (2) capability bounding (no `user_id`, no `place_order` in LLM, cancel gate); (3) minimal exposure (no descriptions in search, `description_untrusted` in menu); (4) `<tool_data nonce="...">` framing with `</tool_data` breakout escaping; (5) seed-time sentence sanitiser (`description_safe`, `injection_flagged` across all 8 flagged restaurants). |
| **Group-Order Isolation** | `GET /api/group/{code}` requires authentication (401 otherwise). Each participant's additions pass *their own* diet/allergen guardrails. `PATCH`/`DELETE /api/group/{code}/items/{dish_id}` scopes strictly to `added_by_user_id == current_user.id` (403 on foreign lines). Any mutation bumps `cart.version` and supersedes the owner's previews. Only the cart owner can preview and place the final order. |
| **CORS & Rate Limiting** | Exact-origin `CORSMiddleware` (no wildcard, no cookies). In-memory per-IP sliding-window limiters on signup, login, and `/api/eval/token`, plus `AsyncRPMLimiter` (`LLM_RPM=15`) in `llm_gateway.py` for Gemini free-tier calls. |

---

## E. Database Schema (9 Tables, Additive-Only)

`users`, `api_tokens` (incl. nullable `revoked_at`), `restaurants`, `dishes` (`spice_level` `0..5`), `carts`, `cart_items` (`UNIQUE(cart_id, dish_id, added_by_user_id)`), `order_previews`, `orders`, `chat_sessions`.

Startup runs `Base.metadata.create_all()` + `ensure_columns()` (adds newly declared nullable columns only—no destructive `DROP`/`ALTER`). Seeding from `twiggy_genie_dataset/` runs only when `restaurants` is empty.

---

## F. Deployment Architecture

```mermaid
flowchart TB
    GH["GitHub Actions (ci.yml)\nPython 3.12 pytest on push/PR\nOptional KEEP_WARM=true cron (*/10m)"]
    Vercel["Vercel Hobby\nStatic React SPA (frontend/dist)\nVITE_API_URL"]
    Render["Render Free\nNative Python 3.12.13 (no Docker)\n512 MB RAM · 0.1 CPU\nuvicorn backend.main:app"]
    Neon["Neon Postgres Free\nmain (prod) · dev (eval)\nDirect URL + sslmode=require"]

    GH -- "curl /api/health\n(no DB hit)" --> Render
    Vercel -- "HTTPS + Bearer" --> Render
    Render -- "pool_size=3, pre_ping, recycle=240" --> Neon
```

- **Cold Starts:** Render Free sleeps after 15 min idle (~60 s wake). `GET /api/health` intentionally skips the DB so keep-warm pings preserve Neon's 100 CU-hours. `google-genai` and `openai` are both imported lazily inside their provider adapters to speed up boot.
- **Stateless Design:** Sessions, carts, previews, orders, and lazy order-lifecycle timelines are all persisted in the DB, so restarts and sleeps lose zero state.
