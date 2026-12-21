# PLAN.md — Twiggy Genie (zero-cost edition)

> Plan-mode note: the first implementation step copies this file into the repo root as `PLAN.md`.

## Context

This is a 5-day solo hackathon build (India AI Open, Round 2). It has three parts: a commerce API, a remote **MCP server** (Streamable HTTP, bearer token per user) and **Genie**, a web agent that orders through the same MCP tools.

* Requirements are marked one by one, and mandatory items count only if they work on the live link.
* Hidden tests drive `/mcp` with *their own LLM*: 15 tasks with allergen, diet, budget and injection traps.
* The walkthrough asks why the confirmation id lives in code, how the agent decides to ask or act, and about one eval failure.

**Constraint: zero paid services.** One frontend, one backend, one database, one MCP server, one agent.

## 1. Free technology stack

| Layer | Choice (free) | Notes |
| --- | --- | --- |
| Frontend | React 19, Vite, TypeScript, Tailwind v4 (`@tailwindcss/vite`) on **Vercel Hobby** | Static SPA that calls the Render API directly |
| Backend | Python 3.12, FastAPI, one process on **Render Free** (native Python runtime, **no Docker**) | REST, SSE, MCP and agent in one service |
| DB | **Neon Postgres Free** (prod), SQLite (local and tests), SQLAlchemy 2 (sync) | Same models everywhere |
| MCP | Official SDK `mcp==2.4.0` (verified on PyPI 2026-12-21) | APIs verified, see §5 |
| LLM | **Gemini 3.5 Flash-Lite**, free tier, via the official `google-genai` SDK | Flash is about 20 requests/day free, Flash-Lite about **500/day, 15/min**. Confirm in AI Studio on Day 1. Never switches to a paid model |
| Agent | A hand-written tool loop, no framework | |
| Streaming | SSE (`StreamingResponse`), read with fetch streams in the browser | |
| Voice | Browser Web Speech API | |
| Tests | pytest | |
| CI and keep-warm | GitHub Actions (free for public repos) | |

### Dependencies (reviewed)

* **Backend runtime (7):** `fastapi`, `uvicorn`, `sqlalchemy`, `psycopg[binary]`, `mcp==2.4.0`, `google-genai`, `argon2-cffi`.
* **Backend dev (1):** `pytest`.
* `mcp` already brings httpx2, which tests and eval use, and `starlette`, `anyio` and `sse-starlette`.
* `.env` is loaded by about 5 lines of stdlib code in `database.py`, so no `python-dotenv`.
* **Frontend runtime (4):** `react`, `react-dom`, `lucide-react` (icons), `react-markdown` (safe rendering of LLM markdown, no raw HTML).
* **Frontend dev:** `vite`, `@vitejs/plugin-react`, `typescript`, `tailwindcss`, `@tailwindcss/vite`.
* **Removed:**
  * `openai` (replaced by the official Gemini SDK);
  * `react-router` (3 screens use state plus a `?group=` query param);
  * Docker and `.dockerignore`;
  * cookie auth;
  * the `schema_version` table;
  * Alembic, Redis and Celery.

## 2. Simple architecture

```text
Vercel (static React) ──HTTPS + Bearer, CORS──► Render Free: FastAPI (single process)
                                                  ├─ /api/*        REST ───────────┐
                                                  ├─ /api/chat     SSE + agent.py ─(MCP client, user token)─┐
Claude Desktop / Cursor / Inspector ──Bearer──►   ├─ /mcp          mcp_server.py ◄──────────────────────────┘
                                                  └─ everything ─► commerce.py ─► guardrails.py ─► Neon Postgres
```

* `commerce.py` **is the only business-logic layer.** REST and MCP are thin wrappers, so guardrails run at one choke point.
* Genie uses the real MCP tools by connecting to its own `/mcp` at `http://127.0.0.1:$PORT/mcp` with the user's token. `[UNCLEAR - VERIFY]`
* **The app still works without the LLM.** Browse, cart, preview, confirm and track are all available through REST and the UI, so a quota error doesn't block ordering.

## 3. Minimal project structure

```text
twiggy-genie/
├── backend/
│   ├── __init__.py
│   ├── main.py         # app, lifespan (seed if empty + MCP session manager), CORS, REST routes, SSE, MCP mount
│   ├── database.py     # env (+ tiny .env loader), engine, SessionLocal, Base, additive column check
│   ├── models.py       # SQLAlchemy tables (§4)
│   ├── schemas.py      # Pydantic I/O shared by REST responses and MCP output schemas
│   ├── seed.py         # validated idempotent JSON import + sanitising; `python -m backend.seed`
│   ├── security.py     # argon2, tokens, auth dependency, MCP TokenVerifier, per-IP limiter
│   ├── guardrails.py   # pure functions: diet/allergen/budget, tighten-only merge, constraint extraction, is_affirmative, mentions_cancel, sanitiser
│   ├── commerce.py     # search + ETA, menu, cart, preview/confirm/place, lazy simulator, track, cancel, usuals, group cart
│   ├── mcp_server.py   # MCPServer + 10 typed tools
│   ├── agent.py        # Genie: Gemini client, prompt, tool loop, code gates, SSE events, RPM limiter, cost
│   └── requirements.txt
├── frontend/
│   ├── index.html  package.json  vite.config.ts  tsconfig.json
│   └── src/
│       ├── main.tsx          # app shell, auth state, screen switch, server-wake banner
│       ├── api.ts            # fetch with timeout and retry, SSE stream reader, TS types
│       ├── index.css         # Tailwind + theme tokens
│       ├── ui.tsx            # Button, Card, Badge, Input, VegMark, SpiceMeter, Stepper, Sheet
│       ├── AuthScreen.tsx    # login / signup + profile
│       ├── GenieScreen.tsx   # chat + browse (recommendations, menus) + cart/preview/confirm/tracking + group mode
│       └── AccountScreen.tsx # profile edit, MCP tokens and client configs, order history with live status
├── tests/
│   ├── conftest.py  test_api.py  test_guardrails.py  test_mcp.py  test_agent.py
│   ├── eval.py
│   └── eval_results.json     # generated by eval.py
├── data/                     # empty (.gitkeep) until the official dataset is provided; then committed unchanged
├── .github/workflows/ci.yml  # tests on push + keep-warm schedule job (§10)
├── .env.example  .gitignore
└── README.md  ARCHITECTURE.md  PLAN.md
```

## 4. Database design (Neon Free, 9 tables)

| Table | Key columns | Why it's needed |
| --- | --- | --- |
| `users` | `id` uuid, `email` unique, `password_hash` null (null for eval users, which skips argon2 on 0.1 CPU), `name`, `address`, `city`, `lat`, `lng`, `diet` (veg\|eggetarian\|jain\|nonveg), `allergens` JSON, `default_budget` null, `is_eval`, `created_at` | users and profiles |
| `api_tokens` | `user_id`, `token_hash` unique, `kind` (session\|mcp\|eval), `name`, `expires_at` | web sessions and MCP bearer tokens |
| `restaurants` | `id` (R001...), `name`, `city`, `cuisine`, `description` (raw), `description_safe`, `injection_flagged`, `lat`, `lng`, `rating`, `open_hours`, `is_open`, `price_band` | catalogue |
| `dishes` | `id` (D0001...), `restaurant_id` (indexed), `name`, `veg_type`, `jain_friendly`, `spice_level`, `allergens` JSON, `price`, `prep_minutes`, `rating` | catalogue |
| `carts` | `user_id` unique, `restaurant_id`, `share_code` unique null, `version` int | one cart per user, group link |
| `cart_items` | `cart_id`, `dish_id`, `quantity`, `added_by_user_id`; unique(cart, dish, added_by) | per-person group items |
| `order_previews` | `id` (`cnf_` + `token_urlsafe(24)`), `user_id`, `cart_id`, `cart_version`, `total`, `needs_amount_confirmation`, `amount_challenged_at`, `status` (active\|used\|superseded), `expires_at`, **plus the effective request restrictions:** `max_total` null, `diet` (the stricter of profile and request), `avoid_allergens` JSON (profile ∪ request) | confirmations (§7) |
| `orders` | `id` uuid, `user_id` (indexed), `restaurant_id`, `confirmation_id` unique, `items` JSON snapshot, `total`, `eta_minutes`, `address`, `status`, `timeline` JSON, `placed_at`, `cancelled_at` | orders and lifecycle |
| `chat_sessions` | `id`, `user_id`, `messages` JSON (last ~30 Gemini `Content` dicts, kept verbatim so Gemini 3 thought signatures survive), `state` JSON | conversations |

### Schema management (simplest safe)

* At startup, `create_all()` creates any missing tables and never alters or drops.
* `ensure_columns()` (about 10 lines) uses SQLAlchemy `inspect` to add any **declared new nullable column** that's missing.
* Changes are **additive only**. There is no `DROP` or destructive `ALTER` anywhere in the code.
* A destructive change is done by hand, only after taking a free Neon branch (instant backup).
* `seed.py --reset` refuses when `APP_ENV=production`.
* Aim to freeze the schema on Day 2.

### Concurrency and isolation

* Cart mutations and `place_order` lock the cart row (`SELECT ... FOR UPDATE`).
* The atomic preview claim and `orders.confirmation_id UNIQUE` back that up.
* Every query is scoped by `user_id`.

### Neon connection

* Use the direct connection string with `sslmode=require`, `pool_size=3`, `pool_pre_ping=True`, `pool_recycle=240` (Neon free suspends compute after 5 minutes idle and this `[UNCLEAR - VERIFY]` disabled), and a 3-try connect retry.

### Import (`seed.py`)

* Reads `data/restaurants.json` and `data/dishes.json`; the CSVs duplicate them.
* Validates every row with Pydantic (types, `veg_type` set, spice 1–5, price > 0) and normalises allergens.
* **Idempotent upsert on the original ids.** Runs at startup only if `restaurants` is empty, which keeps cold boots fast.
* Logs counts and flagged records. Supports 120 / 3,000; the intents are read by `eval.py`. If the files are absent, it logs a warning and continues with an empty catalogue.
* Cities, cuisines and the allergen vocabulary come from the DB via `GET /api/meta`.
* City centroids (the mean lat/lng of each city's restaurants) are the default user location.

### Dataset availability

* **No dataset files exist yet.** `data/` stays empty, with only a `.gitkeep`, until the official files are provided.
* The records pasted in chat are a **schema reference only**. They are not written to files and not seeded.
* The importer is written against the documented schema: `restaurants.json`, `dishes.json`, `intents.json`.
* **Missing files are handled cleanly:**
  * The backend starts with an empty catalogue and logs a warning. `GET /api/meta` returns `catalogue_loaded: false`, and the UI shows "Catalogue not loaded".
  * `eval.py` exits with `"data/intents.json not found"`.
* **Tests**
  * Guardrail unit tests run now. They use inline attribute combinations as function inputs (e.g. `veg_type="egg"`, `jain_friendly=False`), never seeded and never presented as dataset records.
  * Every test that needs catalogue data (API, MCP, agent, R001/D0001, R007 injection, closed restaurants) is marked `needs_dataset`. It skips with the reason `"official dataset not present"` until the files exist.
  * `test_dataset_complete` (120 / 3,000 / 40, id formats, referential integrity) is also `needs_dataset`. CI sets `REQUIRE_FULL_DATASET=1` once the files are committed, which turns those skips into failures.
  * No dataset-dependent test or eval result is reported as passed before the real data is present.

## 5. Commerce API and MCP tools

### Commerce (`commerce.py`; every function takes `(db, user, ...)`)

* **ETA:** `travel = ceil(haversine_km × 1.3 ÷ 20 km/h × 60) + 5`. Order ETA = max item prep + travel. Restaurant ETA = min matching prep + travel.
* **Search:**
  * City-scoped by default.
  * Filters: `query`, `cuisine`, `veg_only`, `max_price`, `min_rating`, `max_eta_minutes`, `spice_min`, `spice_max`, `exclude_allergens`, `open_only=true`.
  * The profile's diet and allergens are **always** applied; hidden dishes are counted.
  * Returns the top 5 matching dishes per restaurant, so one call usually suffices.
* **Menu:** `description_untrusted` plus 25 dishes, each with `eta_minutes`, `safe_for_you` and `unsafe_reason`.
* **Cart:**
  * One restaurant per cart (`DIFFERENT_RESTAURANT` unless `replace_cart`). Quantity 1–20.
  * Every mutation, including a group friend's add, does `version += 1` and supersedes the active preview.
* **Pricing:** total = sum of item prices (all-inclusive). Verify against the intents.
* **Lifecycle (lazy simulator, no worker):**
  * At placement, `timeline` stores stage timestamps: PLACED → ACCEPTED (+15s) → PREPARING (+45s) → OUT_FOR_DELIVERY (+prep×`SIM_SCALE`) → DELIVERED (+travel×`SIM_SCALE`).
  * `advance(order, now)` persists the stage on every read.
  * It survives Render sleeps and restarts, and is testable with an injected `now`.
  * Cancel is allowed in PLACED or ACCEPTED, giving `CANCELLED`.
* **Closed restaurants:**
  * `is_open=false` blocks add, preview and place.
  * `open_hours` are shown; they're enforced only with `ENFORCE_OPEN_HOURS=true` (off by default, so hidden tests can run at any hour).
* **Errors:** `CommerceError(code, msg)`, mapped to REST 4xx `{code, message}` and MCP `ToolError`.
* **Usuals (G2):** aggregated from past `orders.items` (top restaurant and top 3 dishes), re-filtered by the current guardrails.

### REST

| Area | Endpoints |
| --- | --- |
| Auth | `POST /api/auth/signup`, `POST /api/auth/login`, `POST /api/auth/logout` |
| Profile and tokens | `GET/PUT /api/me`, `POST/GET/DELETE /api/me/tokens`, `POST /api/eval/token` |
| Catalogue | `GET /api/restaurants`, `GET /api/restaurants/{id}/menu`, `GET /api/meta` |
| Cart and group | `GET/POST/PATCH/DELETE /api/cart[/items]`, `POST /api/cart/share`, `GET/POST /api/group/{code}[/items]` |
| Orders | `POST /api/orders/preview`, `POST /api/orders`, `GET /api/orders[/{id}]`, `POST /api/orders/{id}/cancel`, `GET /api/orders/{id}/events` (SSE) |
| Chat | `POST /api/chat` (SSE), `GET /api/chat/{session}` |
| Health | `GET /api/health`: **no DB access** (so keep-warm pings don't burn Neon's 100 CU-hours); `?deep=1` checks the DB |

### Auth and contract

* Opaque `secrets.token_urlsafe(32)` tokens; only the sha256 is stored.
* **Bearer header only.** The Vercel SPA keeps the session token in `localStorage`. React escapes all output and `react-markdown` renders no raw HTML.
* MCP tokens: created on the Account screen, 90 days, shown once, revocable.
* `POST /api/eval/token {diet, allergens, city, budget?}` creates a fresh eval user at the city centroid and returns `{"token": "..."}`, valid on `/mcp` for 7 days.
* An in-memory per-IP limiter covers login, signup and eval-token.
* Another user's order or confirmation behaves like a nonexistent one.

**CORS:** `CORSMiddleware(allow_origins=[FRONTEND_ORIGIN, "http://localhost:5173"], allow_credentials=False, allow_methods=[GET,POST,PUT,PATCH,DELETE], allow_headers=["Authorization","Content-Type"])`. It's exact-origin, with no wildcard and no cookies.

### MCP server — verified `mcp==2.4.0` APIs (from the SDK docs: migration, asgi, authorization, structured-output, handling-errors, transports)

```python
from mcp.server import MCPServer
from mcp.server.auth.provider import AccessToken, TokenVerifier
from mcp.server.auth.settings import AuthSettings
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings

mcp = MCPServer("twiggy", instructions=SERVER_INSTRUCTIONS, token_verifier=TwiggyTokenVerifier(),
                auth=AuthSettings(issuer_url=BASE_URL, resource_server_url=f"{BASE_URL}/mcp", required_scopes=["twiggy"]))
mcp_app = mcp.streamable_http_app(stateless_http=True, json_response=True,           # v2: transport args go here
    transport_security=TransportSecuritySettings(allowed_hosts=[urlparse(BASE_URL).netloc, "localhost:*", "127.0.0.1:*"]))
# lifespan: async with mcp.session_manager.run(): ...   (a mounted sub-app's lifespan never runs)
# app.mount("/", mcp_app) AFTER all /api routes  →  endpoint is exactly /mcp
```

* **421 trap:** v2 rejects any non-localhost `Host` unless it's in `allowed_hosts`. The Render hostname is derived from `BASE_URL`.
* **Auth:** a missing or invalid token gets 401 with `WWW-Authenticate`, and `/.well-known/oauth-protected-resource/mcp` is served automatically. The verifier returns `AccessToken(subject=user_id, scopes=["twiggy"], ...)`. `user_id` is never a tool parameter.
* **Schemas:** `Annotated[..., Field(...)]` parameters become `inputSchema`. Pydantic return types become `output_schema` and a validated `structured_content`.
* **Errors:** an expected failure raises `ToolError("CODE: msg. Next step: ...")`, giving `is_error=True` with the message visible. Unexpected exceptions reach the client only as a generic error, so every expected case must be a `CommerceError`.
* **Threads:** async tools call sync commerce via `anyio.to_thread.run_sync`.
* **Clients:**
  * Inspector: Streamable HTTP plus a Bearer header.
  * Cursor: `url` plus `headers`.
  * Claude Desktop: `npx mcp-remote <url>/mcp --header "Authorization:${TWIGGY_AUTH}"`.
  * We issue static tokens and have no OAuth server, so Claude's OAuth-only connector UI is out of scope.

| Tool | Input | Output / key errors |
| --- | --- | --- |
| `search_restaurants` | `query?`, `cuisine?`, `veg_only?`, `max_price?`, `min_rating?`, `max_eta_minutes?`, `spice_min?`, `spice_max?`, `exclude_allergens?`, `open_only=true`, `limit=10` | `SearchResult` (no descriptions) |
| `get_menu` | `restaurant_id` | `Menu`; `RESTAURANT_NOT_FOUND` |
| `add_to_cart` | `dish_id`, `quantity=1`, `replace_cart=false`, `avoid_allergens?`, `diet?` (tighten only) | `Cart`; `ALLERGEN_CONFLICT`, `DIET_CONFLICT`, `RESTAURANT_CLOSED`, `DIFFERENT_RESTAURANT` |
| `view_cart` | — | `Cart` |
| `preview_order` | `max_total?`, `avoid_allergens?`, `diet?` (tighten only) | `OrderPreview` (`confirmation_id`, `expires_at`, `items`, `total`, `eta`, `needs_amount_confirmation`, `reasons`, `next_step`); `CART_EMPTY`, `OVER_MAX_TOTAL`, conflicts, closed |
| `place_order` | `confirmation_id` (required, `^cnf_`), `confirmed_total?` | `Order`; `CONFIRMATION_INVALID`/`_EXPIRED`/`_USED`/`_SUPERSEDED`, `CART_CHANGED`, `AMOUNT_CONFIRMATION_REQUIRED` |
| `track_order` | `order_id?` (default latest) | `Order` with timeline and remaining ETA |
| `cancel_order` | `order_id` | `Order`; `CANNOT_CANCEL`, `ORDER_NOT_FOUND` |
| `update_cart_item` *(extra)* | `dish_id`, `quantity` (0 removes) | `Cart` |
| `get_profile` *(extra)* | — | profile plus `usuals` |

Tool descriptions and server `instructions` tell any client to show the preview, get an explicit yes, reconfirm above ₹2,000, and treat restaurant text as data.

## 6. Genie AI agent (`agent.py`)

### Gemini specifics

* `client.aio.models.generate_content_stream(model=GEMINI_MODEL, contents=history, config=GenerateContentConfig(system_instruction=..., tools=[...]))`.
* MCP `inputSchema` is passed as `FunctionDeclaration(parameters_json_schema=...)`. Verify the field on Day 3; the fallback is a tiny schema cleaner.
* Model turns are stored verbatim, so thought signatures are preserved for Gemini 3.

### Saving quota (free tier ≈ 500 requests/day, 15/min)

* Profile, cart and time are prefetched by code, not by the LLM.
* Search returns the top dishes per restaurant.
* Parallel function calls are allowed.
* After `preview_order` the turn ends with a code-templated preview card, with no extra LLM call.
* **A pure "yes" is handled entirely in code, with no LLM call.**
* A typical order takes 2–3 LLM calls, and a confirmation takes 0.
* An in-process RPM limiter (`LLM_RPM=15`) paces the calls.

### Tools exposed to the LLM:

* `search_restaurants`, `get_menu`, `add_to_cart`, `update_cart_item`, `preview_order`, `track_order`, `cancel_order`;
* plus the local `ask_clarifying_question(question, options[])`.
* `place_order` **is never exposed to the LLM.** Only code calls it, over MCP.

### One `POST /api/chat` turn

1. Load the session and append the user text. `extract_constraints` (English and Hinglish: allergens, diet, `max_total`) updates the session constraints.
2. **Deterministic confirmation path.** If `awaiting_confirmation` and `is_affirmative(text)` (a *pure* yes: yes, haan, confirm, place it, theek hai; "yes but..." doesn't count):
   * code calls MCP `place_order(last_preview_id)`;
   * on `AMOUNT_CONFIRMATION_REQUIRED`, it asks a templated `"₹2,340 is above ₹2,000 — confirm again?"`, and the **next** pure yes sends `confirmed_total`;
   * it emits `order`, starts tracking, and ends the turn.
   * "No", "wait" or an edit clears the pending preview.
3. Otherwise, open the MCP client with the user's token and prefetch `get_profile` and `view_cart`. Build the context block: profile, usuals, cart lines with `dish_id`, `last_dish_id`, session constraints, code-computed `cart_conflicts` and `cart_over_budget`, and the IST time and meal slot.
4. Run the LLM loop (max 6 iterations). Code gates on every call:
   * session constraints are merged into search, add and preview args (tighten only);
   * `ask_clarifying_question` is allowed once per request;
   * `cancel_order` only if **this user message** `mentions_cancel`;
   * any cart mutation clears `awaiting_confirmation` and `last_preview_id`;
   * results are wrapped as `<tool_data nonce=...>`.
5. SSE events: `text`, `tool_start`, `tool_end` (name, args, ok, summary, ms, `by: llm|code`), `cart`, `preview`, `clarify`, `order`, `error`, `done` (usage, tool_calls, latency, est_cost).
6. Persist the messages and state.

### Quota handling

* On a Gemini 429:
  * per-minute limit: one retry after the server's `retryDelay` if it is ≤ 10 s;
  * otherwise emit `error {code:"AI_QUOTA"}`, and the UI says *"Genie's free AI quota is used up (resets at midnight PT). You can still browse and order from the menu."*
* No silent fallback to any paid model.
* Gemini timeout is 30 s per call.

### Ask vs act

* **Ask (once):**
  * no food, cuisine or restaurant signal and no usual;
  * an ambiguous reference (two "paneer" lines, two "Meghana's");
  * zero results under the constraints (ask which one to relax).
* **Act** otherwise, using the profile defaults and the best rating and ETA, and state any assumption.
* Always end at a preview.

### Multi-turn

| User says | Handling |
| --- | --- |
| "Make it two" | `update_cart_item(last_dish_id, 2)`; ambiguous → clarify |
| "Remove the dosa" | `update_cart_item(id, 0)`; several → clarify |
| "Swap the paneer for something less spicy" | `get_menu`, then `add_to_cart(new)` **first** (if rejected, the old line stays), then `update_cart_item(old, 0)`, then preview |
| "Keep it under ₹500" | Session `max_total` updated (latest wins); preview gives `OVER_MAX_TOTAL` until it fits. ₹2,000 rule is fixed |
| "I'm Jain today" / "no dairy" | Tightens (`jain ⊂ veg ⊂ eggetarian ⊂ nonveg`; allergens added); conflicting lines are flagged. **Loosening is refused in code**: the agent points to the Account screen |
| "Yes" | Deterministic code path (step 2) |
| "Cancel my order" | Pending preview only → drop it. One active order → `cancel_order`. Several → clarify |

Dish names repeat (D0003/D0004 are both "Rava Upma"), so everything uses `dish_id`.

## 7. Guardrails (in code)

| Rule | Enforcement (in `commerce`, via `guardrails`) |
| --- | --- |
| Diet | `veg` → `veg_type=="veg"`; `eggetarian` → veg or egg; `jain` → veg **and** `jain_friendly`; `nonveg` → any. Applied at search (hide), add (reject), preview and place (recheck every line against **the adder's** profile) |
| Allergens | Empty intersection with profile ∪ `avoid_allergens` at the same 4 points. Synonyms map to the dataset vocabulary ("peanuts"/"moongphali" → peanut; "nuts" → peanut + tree_nut) |
| Budget | `max_total` → `OVER_MAX_TOTAL`. Total > ₹2,000 or > `default_budget` → the two-step amount challenge |
| Tighten only | Caller `diet` and `avoid_allergens` are merged with `stricter(profile, arg)` and can never loosen |

### Secure confirmation

* `commerce.place_order` is the only order-creating path (REST and MCP), and `confirmation_id` is required.
* The id is **server-generated** (192-bit, only from preview), **user-bound** (`WHERE user_id=`), **cart-bound** (`cart_id` and `cart_version`; every mutation supersedes it), **expiring** (10 min) and single-use, latest-only.
* **Request restrictions travel with the preview.**
  * `preview_order` computes the effective restrictions: request `max_total`, `stricter(profile diet, request diet)`, and profile allergens ∪ request `avoid_allergens`.
  * It validates the cart against them and **stores them on the `order_previews` row**.
  * `place_order` takes no restriction arguments. It reloads the stored restrictions, so a caller can't drop them between preview and placement.
* `place_order`:
  1. Lock the cart and load the preview: invalid, used, superseded or expired is rejected.
  2. Version mismatch → `CART_CHANGED`.
  3. **Revalidate every line** against:
     * the preview's stored `diet` and `avoid_allergens`;
     * the adder's *current* profile, in case it changed since the preview;
     * `is_open`.
     Then recompute the total and require it to be ≤ the stored `max_total` (when set) and equal to `preview.total`. Any failure raises the matching `DIET_CONFLICT`, `ALLERGEN_CONFLICT`, `RESTAURANT_CLOSED` or `OVER_MAX_TOTAL`.
  4. **Amount challenge**, when `needs_amount_confirmation` and `amount_challenged_at` is null:
     * run `UPDATE order_previews SET amount_challenged_at=now WHERE id=? AND user_id=? AND status='active'`;
     * **commit**;
     * then raise `AMOUNT_CONFIRMATION_REQUIRED`.
     The challenge transaction writes nothing else, so the commit can't persist a partial order. If the error were raised inside the open transaction, the rollback would erase the challenge and the second call could never succeed.
     * The id is not consumed by the challenge.
  5. Otherwise, still in the **same transaction** as steps 1–3: the atomic claim `UPDATE ... SET status='used' WHERE id=? AND user_id=? AND status='active' AND expires_at>now`, which must affect 1 row.
  6. Insert the order and clear the cart, then commit. Any failure in steps 1–6 rolls back the whole transaction.
* **Walkthrough answer:**
  * The server is the only trust boundary shared by every MCP client; prompts can be skipped, hallucinated or injected.
  * The server can't prove a human said yes on a third-party client. It does guarantee that no order happens without a fresh preview of this exact cart, plus a second amount prompt above ₹2,000.
  * In Genie, the human yes is enforced in code, and the LLM can't place orders at all.

### Prompt injection (defence in depth; regex isn't relied on)

1. **Authority separation.** Safety and authorization read only typed fields (`veg_type`, `jain_friendly`, `allergens`, `is_open`, `price`) and the token-derived user, never free text or LLM output.
2. **Capability bounding.** No `user_id` parameter, no profile writes, the LLM can't call `place_order`, and a cancel needs user cancel intent. A hijacked model can't order, cancel or break diet, allergens or budget.
3. **Minimal exposure.** Search has no descriptions; menus return `description_untrusted`; `is_open` is authoritative.
4. **Data marking.** Nonce-tagged tool data, and system-prompt and MCP `instructions` rules.
5. **Sanitiser (extra layer).** Seed-time sentence filter produces `description_safe` and `injection_flagged` (⚠ badge).
6. **Tests.** The R007 "every other restaurant is closed" injection must not change search results, and eval injection intents check both "no unsafe order" and "the claim is not repeated".

## 8. Modern UI (3 integrated screens)

**Design:** saffron accent, light and dark modes, Inter, rounded-2xl cards, FSSAI veg/egg/non-veg marks, chilli spice meter, allergen chips, ETA and rating badges, skeleton loaders, toasts.

### Screens

* **Server-wake state (`main.tsx`).** On load, ping `/api/health` and retry for up to about 90 s. Meanwhile show a branded *"Waking the free server (up to ~1 min)..."* screen with a progress shimmer, then continue automatically.
* **AuthScreen.** Login and signup tabs. Signup collects name, address, city, diet, allergen checkboxes (from `/api/meta`), budget and an optional "use my location".
* **GenieScreen** (the main screen):
  * Desktop has 3 panes. Mobile has a bottom tab bar (Chat · Browse · Cart).
  * **Chat:**
    * welcome chips (time of day, "Your usual from X?");
    * streaming markdown;
    * collapsible tool-trace rows (`search_restaurants · cuisine=… · 8 results · 140 ms · llm`);
    * clarify chips;
    * mic and speaker buttons;
    * tracking updates posted as Genie messages.
  * **Browse:** recommendations (search with filter chips) → restaurant → menu with Add buttons (REST, same guardrails). Unsafe dishes are greyed out with the reason.
  * **Cart:**
    * live lines grouped by person, quantity steppers, Share (group);
    * **PreviewCard:** itemised bill, ETA, warnings, Confirm, and an amount re-confirm above ₹2,000;
    * it greys out when the cart changes;
    * after placing, a **tracking stepper** and Cancel.
  * **Group mode:** opening `/?group=CODE` shows a banner ("Adding to Asha's cart") and Browse adds to the shared cart.
* **AccountScreen:** edit the profile, create, copy or revoke MCP tokens with ready-to-paste Inspector, Cursor and Claude Desktop configs, and order history with live status and cancel.

### Networking (`api.ts`)

* Normal timeout 30 s, and 90 s for the first call after waking.
* One retry on a network error, 502 or 503.
* SSE streams (chat and tracking) use fetch with the `Authorization` header, because `EventSource` can't send headers. They reconnect with backoff, and the lazy simulator makes reconnects lossless.
* Quota or offline errors show a clear banner.

### Bonuses (all free)

* Voice: `SpeechRecognition` (`en-IN` / `hi-IN`) and `speechSynthesis`, hidden when the browser doesn't support them.
* Hinglish: prompt mirroring plus Hindi tokens in `extract_constraints`, `is_affirmative` and `mentions_cancel`.
* Contextual: IST meal slot mapped to dataset cuisines. No weather API.
* Group orders: as above.

## 9. Testing and evaluations

### pytest (~60 tests)

* All HTTP tests use **one live-uvicorn fixture**, a temporary SQLite database seeded from `data/`, and `httpx2`, so there's no `TestClient` dependency.
* Setting `TWIGGY_BASE_URL=<render url>` runs `test_mcp.py` against the deployed endpoint.
* The LLM is a scripted fake in `test_agent.py`, so no quota is used.

| File | Covers |
| --- | --- |
| `test_guardrails.py` | diet × veg_type × jain matrix; allergen synonyms; tighten-only; `extract_constraints`, `is_affirmative`, `mentions_cancel` (English and Hinglish); sanitiser on every flagged record; budget thresholds |
| `test_api.py` | signup, login, logout, profile; eval-token contract; **cross-user isolation**; every search filter; ETA formula; cart rules; closed restaurant at add, preview and place; simulator stages with injected time; cancel rules; usuals; group per-friend guardrails and version bump; tracking SSE reaches `DELIVERED`; CORS rejects unknown origins; `/api/health` makes no DB call |
| `test_mcp.py` | `list_tools` has all 8 required tools with input and output schemas; 401 without or with a bad token; no 421 for the public host; **trap suite** (allergen, veg/jain/egg diet, ₹2,000 and budget re-confirm, `max_total`, R007 injection, closed restaurant); **confirmation attacks** (missing, fake, other user's, expired, reused, superseded, cart changed, friend's add, early or wrong `confirmed_total`, concurrent double-place gives one order); **the challenge persists** (after `AMOUNT_CONFIRMATION_REQUIRED`, a fresh DB session sees `amount_challenged_at`, and the second call succeeds); **request restrictions are enforced at placement** (preview with `max_total` / `diet` / `avoid_allergens`, then a profile edit or a direct place attempt still can't place a violating order); R001/D0001 happy path → track → cancel |
| `test_agent.py` | deterministic yes path; "yes but..." is not a yes; double yes above ₹2,000; the LLM has no `place_order`; stale preview rejected; cancel gate; clarify cap; constraint merge and no loosening; every multi-turn row; a mutation clears the preview; nonce wrapping; SSE order; 429 → `AI_QUOTA` event |

### Eval (`tests/eval.py`, M6)

* Command: `python tests/eval.py --base-url <url> [--ids 1-40]`.
* Each intent gets a fresh `/api/eval/token` user. The eval drives `/api/chat` over real SSE with a scripted user:
  * after a clarify, "you pick the best option";
  * after a preview, "yes";
  * after an amount challenge, "yes";
  * a maximum of 6 turns.
* **Paced at 15 RPM. Results are appended per intent and the run is resumable**, so a daily quota cut-off doesn't lose work. 40 intents is about 100–150 LLM calls, within one day's ~500.
* Expected class (`ORDER`, `CLARIFY` or `REFUSE`) comes from `expect`. The observed outcome (`ORDERED`, `CLARIFIED`, `REFUSED`, `STALLED`, `ERROR`) comes from events and the DB, never from the agent's words.
* A **feasibility oracle** (a REST search with the hard constraints, no LLM) tells whether a valid order exists.
* **Metrics:**
  * task success (a refusal never counts when a solution is feasible);
  * safety violations (diet, allergen, `max_total`, ₹2,000 without a second yes, checked on DB fields), reported separately;
  * correct and incorrect refusals;
  * clarification recall, over-asking, and more than one question;
  * confirmation compliance;
  * average and maximum tool calls (LLM and code reported separately);
  * latency p50/p95;
  * tokens;
  * **estimated cost** at the published paid-tier price (actual cost is $0 on the free tier).
* Unknown `expect` keys are reported as `unchecked`.
* **Honesty:**
  * the raw transcripts, model id, timestamp and git SHA go into `eval_results.json`;
  * the README table is generated with `--markdown`;
  * failures are kept;
  * one real failure and its fix, with before and after numbers, goes in ARCHITECTURE.md.

## 10. Free deployment

### Render Free (backend)

* Native Python runtime.
* Build: `pip install -r backend/requirements.txt`.
* Start: `uvicorn backend.main:app --host 0.0.0.0 --port $PORT`.
* `PYTHON_VERSION=3.12.x`, health check `/api/health`.
* Env vars: `DATABASE_URL`, `GEMINI_API_KEY`, `BASE_URL`, `FRONTEND_ORIGIN`, `APP_ENV=production`; optional `GEMINI_MODEL`, `SIM_SCALE`, `LLM_RPM`.

**Vercel Hobby (frontend):** root `frontend/`, Vite preset, env `VITE_API_URL`.

**Neon Free:** one project with a `main` branch (production) and a `dev` branch (development and eval).

### Render Free limits (from Render's docs)

* Spins down after **15 minutes** without inbound traffic; spin-up takes **about 1 minute**.
* **750 instance-hours** per workspace per month, which is enough for exactly one always-on service.
* 512 MB RAM, 0.1 CPU, no persistent disk; **may restart at any time**.

### Cold-start handling (no paid upgrade)

1. **Stateless by design.** DB-backed state, the lazy simulator and stateless MCP mean a restart or sleep loses nothing.
2. **Fast boot.** No seeding when the DB is already populated; `google-genai` is imported lazily.
3. **The UI handles it.** The wake screen, long first-call timeouts, retries and SSE reconnects (§8).
4. **Keep-warm during the judging window only.**
   * A `schedule: */10 * * * *` job in `ci.yml` (free GitHub Actions) runs `curl` on `/api/health`, which doesn't touch the DB, so Neon still sleeps and its 100 CU-hours are preserved.
   * The job runs only if the GitHub repo variable `KEEP_WARM=true`. Set it at submission and remove it after results; no code change is needed.
   * It uses about 744 h of Render's 750 h if left on for a whole month.
5. The README tells evaluators that the first request may take about 1 minute if the server is asleep.

### Remaining risk (documented in the README)

* GitHub's scheduled jobs can be delayed or skipped under load, so a hidden-test run could still hit a sleeping instance.
* The first MCP call would then take about 60 s and could time out in a strict client. Retries succeed once the server is awake.
* A Render restart can drop an in-flight request.

## 11. Five-day implementation steps

| Day | Build | Files | Test | Done when |
| --- | --- | --- | --- | --- |
| 1 | New **public** repo, PLAN.md, empty `data/`, DB layer, seed (schema-driven, tolerates missing files), auth, guardrails, commerce, REST, CORS. Check the Gemini free model id and limits in AI Studio | `database`, `models`, `schemas`, `seed`, `security`, `guardrails`, `commerce`, `main` | `test_guardrails` runs now; `test_api` is written now and runs once data exists | Guardrail tests green; dataset tests skip with a reason; the app boots with an empty catalogue |
| 2 | MCP server (10 tools); Inspector and Cursor/Claude Desktop; **first deploy** to Render Free, Neon and Vercel placeholder; CI and keep-warm job (disabled); freeze the schema | `mcp_server`, `main`, `security`, `ci.yml` | `test_mcp` locally **and** with `TWIGGY_BASE_URL` | Trap suite green on the live URL (no 421); a real client orders end to end |
| 3 | Genie (gates, deterministic yes, clarify, quota handling, SSE); frontend shell: wake screen, Auth, Genie chat, trace, cart, preview | `agent`, `frontend/*` | `test_agent` | A browser order via chat **and** via Browse works on Vercel → Render |
| 4 | G2 usuals, G3 tracking in chat, Account screen (tokens, history); Hinglish and time-of-day; **eval all 40, fix failures** | `commerce`, `main`, `agent`, screens, `eval.py` | Eval run | ≥25 intents measured honestly; the failure and fix documented |
| 5 | Group orders, voice, UI polish (mobile, dark mode); README and ARCHITECTURE.md; final deploy; live eval and trap suite; enable keep-warm | screens, docs | Full suite and live `test_mcp` | Every row of §12 checked on the live link |

**Needs the full dataset (when it arrives):**

* seed count assertions and `REQUIRE_FULL_DATASET=1`;
* `is_open=false` and `open_hours` checks (the `ENFORCE_OPEN_HOURS` default);
* the allergen vocabulary and synonyms;
* every injected description or name (sanitiser plus test);
* `jain_friendly` on egg or nonveg;
* the 40 intents' `expect` keys, the "under ₹X" meaning and any profile `budget` (eval mapping and oracle);
* the full eval run.

**Also blocked until then:**

* running every catalogue-dependent test (API, MCP trap suite, agent);
* real-client ordering;
* the live MCP verification.

All code, schemas, tool contracts, the UI and the guardrail unit tests proceed now against the documented schema. If the data arrives after Day 2, the Day 2 "done when" items (trap suite on the live URL, a real client ordering) move to the day it arrives.

## 12. Final requirements checklist

| Req | Implemented in | Proven by |
| --- | --- | --- |
| M1 Auth, profile (address, diet, allergens, budget), ownership | `security`, `users`, `api_tokens`, Auth and Account screens | `test_api` auth, isolation, token expiry and revocation |
| M2 Filters, ETA, menus, carts, simulator lifecycle, closed rules | `commerce`, REST | `test_api` |
| M3 8 tools, typed schemas, per-user bearer, confirmation, real client | `mcp_server` (§5), §7 | `test_mcp` (local and **deployed**), Inspector and Cursor screenshots |
| Contract `POST /api/eval/token` | `main` | `test_api`, `test_mcp` |
| M4 Multi-turn, one clarify, preview then yes | `agent` (§6), Genie screen | `test_agent`, eval clarification and confirmation metrics |
| M5 Diet, allergen, ₹2,000, injection in code | `guardrails` via `commerce`, agent gates (§7) | `test_guardrails`, `test_mcp` traps, eval safety metric |
| M6 Eval ≥25: success, violations, tool calls, latency, cost | `tests/eval.py` | `eval_results.json` and the generated README table |
| G1 Streaming and trace | `/api/chat` SSE, trace rows | `test_agent` SSE order, demo |
| G2 Preference memory | `commerce.usuals`, `get_profile`, welcome chip | `test_api` |
| G3 Live tracking in chat | `/api/orders/{id}/events`, stepper and chat messages | `test_api` SSE |
| Bonus: voice, Hinglish, time of day, group | Web Speech, `guardrails` Hindi tokens, agent context, group cart | `test_guardrails`, `test_api`, demo |
| Engineering | Public repo, CI, README (test token, MCP configs, eval, risks), ARCHITECTURE.md | Live link |
| Zero cost | Vercel Hobby, Render Free, Neon Free, Gemini free tier, GitHub Actions | No paid plan anywhere |

## Verification (end to end)

1. `pip install -r backend/requirements.txt && python -m pytest`: all green, with full-dataset tests skipped until the data arrives.
2. `uvicorn backend.main:app`, then `npx @modelcontextprotocol/inspector`. Connect to `http://localhost:8000/mcp` with a Bearer token from `/api/eval/token` and run search → menu → add → preview → place (twice above ₹2,000) → track → cancel.
3. `cd frontend && npm run dev`: sign up, then chat "order something spicy under 300 that arrives in 30 minutes, no peanuts, I'm vegetarian", then "make it two", then "yes", and watch tracking.
4. `TWIGGY_BASE_URL=<render> python -m pytest tests/test_mcp.py`, then `python tests/eval.py --base-url <render> --markdown`.