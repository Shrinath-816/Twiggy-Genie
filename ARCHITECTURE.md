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
        Agent["Genie Agent Loop\nbackend/agent.py\n(google-genai, no framework)"]
        MCP["/mcp Streamable HTTP\nbackend/mcp_server.py\n(mcp==2.4.0, 10 tools)"]
        Sec["Auth & TokenVerifier\nbackend/security.py"]
        Comm["Commerce Layer\nbackend/commerce.py\n(single choke point)"]
        Guard["Guardrails & Sanitiser\nbackend/guardrails.py"]
    end

    Gemini["Gemini API\n(free tier, 15 RPM)"]
    DB[("Neon Postgres Free\n(SQLite locally & tests)")]

    Browser -- "HTTPS + Bearer\nCORS exact-origin" --> REST
    Browser -- "fetch SSE + Bearer" --> Agent
    ExtMCP -- "Streamable HTTP + Bearer" --> MCP
    Agent -- "MCP client (user token)\nhttp://127.0.0.1:$PORT/mcp" --> MCP
    Agent -- "Streaming tool loop" --> Gemini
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
    participant G as Gemini API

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
            A->>G: generate_content_stream(history, system_prompt, tool_decls)
            G-->>A: text and/or function_calls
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
| **CORS & Rate Limiting** | Exact-origin `CORSMiddleware` (no wildcard, no cookies). In-memory per-IP sliding-window limiters on signup, login, and `/api/eval/token`, plus `AsyncRPMLimiter` (`LLM_RPM=15`) on Gemini calls. |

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

- **Cold Starts:** Render Free sleeps after 15 min idle (~60 s wake). `GET /api/health` intentionally skips the DB so keep-warm pings preserve Neon's 100 CU-hours. `google-genai` is imported lazily to speed up boot.
- **Stateless Design:** Sessions, carts, previews, orders, and lazy order-lifecycle timelines are all persisted in the DB, so restarts and sleeps lose zero state.
