# Twiggy Genie

AI food-ordering backend, remote MCP server, and React web app built for the **India AI Open** assignment.

## 1. Project Overview

Twiggy Genie lets users discover restaurants, browse menus, manage carts, and place/track orders through natural language while enforcing every safety and confirmation rule in deterministic backend code.

- **Web assistant (Genie):** `POST /api/chat` (SSE) runs a hand-written tool-calling loop routed through a centralized LLM fallback gateway (`Gemini → OpenAI → Grok`) that calls the backend's own `/mcp` tools.
- **External MCP access:** Compatible clients (MCP Inspector, Cursor, Claude Desktop, or evaluator harnesses) connect directly to `/mcp` over Streamable HTTP using per-user Bearer tokens and share the exact same commerce logic and guardrails.

Example request:

> *"Order something veg under ₹500 in Bengaluru with no peanuts."*

Genie extracts the stricter constraints (`veg`, exclude `peanut`, max ₹500), queries open Bengaluru restaurants via `search_restaurants`, inspects a menu with `get_menu`, adds a safe dish via `add_to_cart`, calls `preview_order`, and stops for explicit user confirmation. Final order placement (`place_order`) runs strictly through deterministic backend confirmation—never by LLM decision alone.

### Assignment Coverage

| Requirement | Status | Implementation |
| --- | --- | --- |
| M1 – Auth and profile | Implemented & tested | Argon2 auth, SHA-256 opaque bearer tokens, `diet`/`allergens`/`default_budget`, per-user isolation (`backend/security.py`, `backend/main.py`) |
| M2 – Commerce API | Implemented & tested | 120 restaurants / 3,000 dishes across 6 cities, Haversine ETA, `spice_level` 0–5, closed-restaurant blocking (`is_open=false`), cart, order lifecycle (`backend/commerce.py`) |
| M3 – MCP server | Implemented & tested | Remote Streamable HTTP at `/mcp`, Bearer `TwiggyTokenVerifier`, all 8 required tools + 2 extra tools, typed schemas, `preview_order → confirmation_id → place_order` (`backend/mcp_server.py`) |
| M4 – Genie agent | Implemented & tested (mock) | Hand-written tool loop over `/mcp`, multi-turn cart editing, single clarifying question cap, deterministic confirmation path (`backend/agent.py`); live LLM run pending credentials |
| M5 – Guardrails | Implemented & tested | Diet hierarchy, 7-allergen vocabulary + Hinglish synonyms, ₹2,000 / `default_budget` reconfirmation, prompt-injection sanitisation across 8 flagged restaurants (`backend/guardrails.py`) |
| M6 – Evaluations | Partial (mock done; live pending) | `tests/eval.py` executes all **40** official intents end to end through real `agent.py` + live `/mcp` + SQLite in `mock_deterministic` mode; **live LLM evaluation (`--mode live`) has not been run yet** |

---

## 2. Key Features

- **AI-powered food ordering:** Hand-written Gemini tool-calling loop (`backend/agent.py`) with a centralized multi-provider fallback gateway (`backend/llm_gateway.py`: `Gemini → OpenAI → Grok`). `place_order` is never exposed to the LLM.
- **Restaurant and menu discovery:** Search by query, cuisine, `veg_only`, `max_price`, `min_rating`, `max_eta_minutes`, `spice_min`/`spice_max` (**0–5**), `exclude_allergens`, and `open_only`, plus Haversine-based delivery ETA and full menu retrieval (`GET /api/restaurants`, `GET /api/restaurants/{restaurant_id}/menu`).
- **Cart and order management:** Single-restaurant cart enforcement, quantity bounds (1–20), cart versioning, optional `replace_cart`, explicit `preview_order`, single-use `confirmation_id`, and `PLACED`/`ACCEPTED` cancellation. All REST cart/order flows also work without any LLM configured.
- **MCP integration:** Official Python MCP SDK (`mcp==2.4.0`) mounted at `/mcp` using stateless Streamable HTTP, JSON responses, DNS rebinding protection (`TransportSecuritySettings`), RFC 9728 metadata (`/.well-known/oauth-protected-resource/mcp`), and Bearer token verification.
- **Multi-turn conversations:** Persistent `chat_sessions` table in DB storing messages, active constraints, and pending preview state across turns, supporting cart edits, clarification replies, and pure `"yes"` / `"haan"` confirmation with 0 LLM calls.
- **Authentication and user isolation:** Email/password signup and login (`argon2-cffi`), opaque SHA-256-hashed tokens (`session`, `mcp`, `eval`) with soft revocation (`revoked_at`), expiry checks, and strict ownership scoping (404 on foreign resources).
- **Dietary and allergen guardrails:** Tighten-only restriction merging across profile + chat history + current turn + tool args (`jain ⊂ veg ⊂ eggetarian ⊂ nonveg`), 7 canonical allergens with English/Hinglish synonyms, `max_total` enforcement, and prompt-injection sanitisation.
- **Order confirmation and tracking:** Two-step confirmation (`preview_order → confirmation_id → place_order`), reconfirmation challenge above **₹2,000** (or user `default_budget`), lazy order lifecycle simulation, and SSE order tracking (`/api/orders/{order_id}/events`).
- **Streaming and implemented bonus features:**
  - SSE streaming for chat events (`/api/chat`) and order tracking (`/api/orders/{order_id}/events`).
  - Account screen (`frontend/src/AccountScreen.tsx`) for profile editing, MCP token lifecycle (create once, list status, revoke), copyable client configs, and full order history.
  - **Usuals** personalization from persisted order history filtered by current guardrails and `is_open`.
  - **In-chat order tracking** updates.
  - **Group orders** (`/?group=CODE`) with per-participant cart isolation (403 on modifying another participant's line), individual subtotals, per-user guardrails, and owner-only preview/placement.
  - **Voice I/O** using native browser Web Speech APIs (`SpeechRecognition` `en-IN`/`hi-IN` and `speechSynthesis`).
  - **Dark mode** (OS-aware + `localStorage`) and cold-start wake screen on `/api/health` retries.

---

## 3. Architecture

```mermaid
flowchart LR
    subgraph Clients
        Web["React 19 Web App\n(frontend/)"]
        ExtMCP["External MCP Clients\n(Inspector / Cursor / Claude)"]
    end

    subgraph Backend["FastAPI Service (backend/main.py)"]
        REST["Commerce REST API\n/api/*"]
        Chat["Genie Agent\n/api/chat (SSE)\nbackend/agent.py"]
        GW["LLM Fallback Gateway\nbackend/llm_gateway.py"]
        MCP["MCP Server (Streamable HTTP)\n/mcp\nbackend/mcp_server.py"]
        Auth["Security & TokenVerifier\nbackend/security.py"]
        Core["Commerce Logic + Guardrails\nbackend/commerce.py\nbackend/guardrails.py"]
        Sim["Lazy Order Lifecycle Simulator\n(_compute_order_status)"]
    end

    LLMs["Gemini (primary)\n→ OpenAI (fallback 1)\n→ Grok (fallback 2)"]
    DB[("SQLite (local/tests)\nNeon Postgres (prod)")]

    Web -->|"REST + Bearer"| REST
    Web -->|"SSE + Bearer"| Chat
    ExtMCP -->|"Streamable HTTP + Bearer"| MCP

    REST --> Auth --> Core
    Chat --> Auth
    Chat <--> GW <--> LLMs
    Chat -->|"Internal HTTP MCP calls\n(place_order hidden from LLM;\ncode-only on explicit yes)"| MCP
    MCP --> Auth
    MCP --> Core
    Core --> Sim
    Core <--> DB
```

| Component | Responsibility |
| --- | --- |
| React 19 Web App (`frontend/`) | Auth, Chat, Restaurant Browse, Cart/Group Orders, Order Preview/Confirm, Tracking, Account, Voice, Dark Mode |
| Commerce REST API (`backend/main.py`) | HTTP endpoints, CORS (`FRONTEND_ORIGIN`), SSE streaming, rate limiting, `/mcp` mount |
| Genie Agent (`backend/agent.py`) | Prefetches profile/cart, calls LLM gateway, invokes 7 allowed MCP tools (+ local `ask_clarifying_question`), executes `place_order` only in deterministic code |
| LLM Fallback Gateway (`backend/llm_gateway.py`) | Strict sequential priority `Gemini → OpenAI → Grok`, retryable error classification, secret scrubbing, normalized responses |
| MCP Server (`backend/mcp_server.py`) | Exposes 10 typed tools over Streamable HTTP with per-user Bearer auth and DNS rebinding protection |
| Security (`backend/security.py`) | Argon2 password hashing, SHA-256 opaque tokens, rate limiters, `TwiggyTokenVerifier` |
| Commerce & Guardrails (`backend/commerce.py`, `backend/guardrails.py`) | Single business-logic choke point enforcing diet, allergen, budget, open-state, injection, and confirmation rules |
| Order Lifecycle Simulator (`backend/commerce.py`) | Computes live order status lazily from timestamps on read/SSE poll; no background worker required |
| Database (`backend/models.py`, `backend/database.py`) | 9 SQLAlchemy tables: `users`, `api_tokens`, `restaurants`, `dishes`, `carts`, `cart_items`, `order_previews`, `orders`, `chat_sessions` |

---

## 4. Technology Stack

| Layer | Technology |
| --- | --- |
| Frontend | React 19, Vite 7, TypeScript 5.9, Tailwind CSS v4, `lucide-react`, `react-markdown` |
| Backend | Python 3.12 (`3.12.13`), FastAPI, Uvicorn, SQLAlchemy 2, `psycopg[binary]`, `argon2-cffi` |
| Agent framework | Hand-written Python tool-calling loop (`backend/agent.py`, no LangChain/LangGraph) |
| LLM providers | `google-genai` (`gemini-3.5-flash-lite`) → `openai` (`gpt-6-luna`) → xAI Grok (`grok-4.7`, OpenAI-compatible API at `https://api.grok.com/v1`) |
| MCP implementation | Official Python MCP SDK `mcp==2.4.0` (Streamable HTTP, `TwiggyTokenVerifier`) |
| Database | SQLite (local/tests), Neon PostgreSQL (production) |
| Streaming | Server-Sent Events (SSE) for `/api/chat` and `/api/orders/{order_id}/events` |
| Deployment | Vercel Hobby (frontend), Render Free (backend), Neon Postgres Free (DB), GitHub Actions (CI & optional keep-warm) |
| Testing | `pytest`, `httpx2`, `tests/eval.py` (40-intent harness) |

---

## 5. Local Setup and Execution

### Prerequisites

- Python **3.12** (tested on `3.12.13`)
- Node.js **20+** and `npm`

### 1. Clone the repository

```bash
git clone https://github.com/Shrinath-816/Twiggy-Genie.git
cd Twiggy-Genie
```

### 2. Install dependencies

Backend (using `uv` to create a Python 3.12 venv; standard `python3.12 -m venv` also works):

```bash
uv venv --python 3.12 .venv312
uv pip install --python .venv312/Scripts/python.exe -r backend/requirements.txt
```

*(On macOS/Linux, use `.venv312/bin/python` instead of `.venv312/Scripts/python.exe`.)*

Frontend:

```bash
npm --prefix frontend install
```

### 3. Configure environment variables

```bash
cp .env.example .env
cp frontend/.env.example frontend/.env
```

Edit `.env` to add `GEMINI_API_KEY` if you want live AI chat (and optional `OPENAI_API_KEY` / `XAI_API_KEY` fallbacks). Browse, Cart, Preview, Confirm, Track, and MCP work without LLM keys.

### 4. Initialize and seed the database

The backend auto-creates tables and seeds from `twiggy_genie_dataset/` if empty on startup. To seed explicitly:

```bash
.venv312/Scripts/python.exe -m backend.seed
```

### 5. Start the backend

```bash
.venv312/Scripts/python.exe -m uvicorn backend.main:app --reload --port 8000
```

Health check: `http://localhost:8000/api/health` · MCP endpoint: `http://localhost:8000/mcp`

### 6. Start the frontend

```bash
npm --prefix frontend run dev
```

Production build check:

```bash
npm --prefix frontend run build
```

---

## 6. Environment Variables

Only variables actually read by the backend/frontend source code are listed.

| Variable | Purpose | Required |
| --- | --- | --- |
| `APP_ENV` | `development` or `production` (blocks `seed --reset` in `production`) | No (default `development`) |
| `DATABASE_URL` | SQLite path locally (`sqlite:///./twiggy.db`) or Neon Postgres URL (`sslmode=require`) | Yes (defaults to local SQLite) |
| `BASE_URL` | Public backend origin; populates MCP `allowed_hosts` and `resource_server_url` | Yes in prod (default `http://localhost:8000`) |
| `FRONTEND_ORIGIN` | Exact allowed CORS origin for the React app (no wildcard) | Yes in prod (default `http://localhost:5173`) |
| `DATASET_DIR` | Path to unmodified dataset folder | No (default `twiggy_genie_dataset`) |
| `ENFORCE_OPEN_HOURS` | Enable IST `open_hours` window checks (supports overnight wraparound) | No (default `false`) |
| `SIM_SCALE` | Multiplier for simulated order prep/travel durations | No (default `1.0`) |
| `LLM_RPM` | In-process sliding-window pacing for Gemini free tier | No (default `15`) |
| `LLM_TIMEOUT_SECONDS` | Per-provider request timeout in seconds | No (default `30`) |
| `GEMINI_API_KEY` | Primary LLM provider key (Google Gemini) | Yes for AI chat |
| `GEMINI_MODEL` | Gemini model ID | No (default `gemini-3.5-flash-lite`) |
| `OPENAI_API_KEY` | Optional first fallback provider key (OpenAI; skipped if unset) | No |
| `OPENAI_MODEL` | OpenAI model ID | No (default `gpt-6-luna`) |
| `XAI_API_KEY` | Optional second fallback provider key (xAI Grok; skipped if unset) | No |
| `GROK_MODEL` | xAI Grok model ID | No (default `grok-4.7`) |
| `INTERNAL_MCP_URL` | Override URL used by `agent.py` to reach `/mcp` internally | No (auto-derived) |
| `LOG_LEVEL` | Backend/MCP log level | No (default `INFO`) |
| `ORDER_SSE_POLL_SECONDS` | Polling interval for `/api/orders/{order_id}/events` | No (default `1.0`) |
| `PORT` | Listen port injected by Render (`uvicorn ... --port $PORT`) | Render only |
| `VITE_API_URL` | Build-time backend origin used by the Vite React frontend | Yes (frontend; default `http://localhost:8000`) |

---

## 7. MCP Integration

- **Endpoint:** `<BASE_URL>/mcp`
- **Transport:** Streamable HTTP (`stateless_http=True`, `json_response=True`) via `mcp==2.4.0`
- **Authentication:** `Authorization: Bearer <token>` verified by `TwiggyTokenVerifier` (`scopes=["twiggy"]`, `validate_token_resource=True`). Tokens resolve directly to the owning `User` on every call; `user_id` is never a tool parameter.
- **Host security:** `TransportSecuritySettings(enable_dns_rebinding_protection=True, allowed_hosts=...)` derived from `BASE_URL` to prevent HTTP 421 on reverse proxies.
- **Metadata:** RFC 9728 protected-resource metadata served at `/.well-known/oauth-protected-resource/mcp`.

### Connecting and Testing

Obtain a token via **Account → MCP Tokens** in the UI or via `POST /api/eval/token` (Section 8).

- **MCP Inspector:** Run `npx @modelcontextprotocol/inspector`, select **Streamable HTTP**, set URL to `<BASE_URL>/mcp`, and add header `Authorization: Bearer <token>`.
- **Cursor (`~/.cursor/mcp.json`):**

```json
{
  "mcpServers": {
    "twiggy": {
      "url": "<BASE_URL>/mcp",
      "headers": {
        "Authorization": "Bearer <token>"
      }
    }
  }
}
```

- **Claude Desktop** (via `mcp-remote`):

```json
{
  "mcpServers": {
    "twiggy": {
      "command": "npx",
      "args": ["mcp-remote", "<BASE_URL>/mcp", "--header", "Authorization:${TWIGGY_AUTH}"],
      "env": {
        "TWIGGY_AUTH": "Bearer <token>"
      }
    }
  }
}
```

### MCP Tools

All 8 required tools (plus 2 helper tools) delegate directly to `backend/commerce.py` and use typed `Annotated[..., Field(...)]` input schemas and Pydantic output schemas:

| Tool | Purpose | Key Input Parameters |
| --- | --- | --- |
| `search_restaurants` | Search open restaurants and safe dishes in the user's city (free-text descriptions omitted) | `query?`, `cuisine?`, `veg_only=false`, `max_price?`, `min_rating?`, `max_eta_minutes?`, `spice_min?` (0–5), `spice_max?` (0–5), `exclude_allergens?`, `open_only=true`, `limit=10` (1–50) |
| `get_menu` | Fetch a restaurant's menu, per-dish safety flags, ETA, and `description_untrusted` | `restaurant_id` (`^[Rr]\d{3}$`) |
| `add_to_cart` | Add a dish by ID; enforces closed-restaurant, single-restaurant, diet, and allergen rules | `dish_id` (`^[Dd]\d{4}$`), `quantity=1` (1–20), `replace_cart=false`, `avoid_allergens?`, `diet?` |
| `view_cart` | Return the authenticated user's cart, items, totals, ETA, and `version` | *(none)* |
| `preview_order` | Validate cart + guardrails and mint a single-use `confirmation_id` (10 min TTL) | `max_total?`, `avoid_allergens?`, `diet?` |
| `place_order` | Place an order from a valid `confirmation_id`; enforces high-value reconfirmation | `confirmation_id` (`^cnf_[A-Za-z0-9_\-]+$`), `confirmed_total?` |
| `track_order` | Return live simulated order status and remaining ETA (defaults to latest order) | `order_id?` |
| `cancel_order` | Cancel an order while status is `PLACED` or `ACCEPTED` | `order_id` |

Two additional tools are registered on `/mcp`: `update_cart_item(dish_id, quantity [0–20])` and `get_profile()`.

### Order Confirmation Workflow

```text
preview_order → confirmation_id (cnf_..., 10 min TTL, single-use) → place_order
```

Backend enforcement in `backend/commerce.py`:

- `preview_order` binds `confirmation_id` to `user_id`, `cart_id`, `cart_version`, effective `diet`/`allergens`/`max_total`, and total.
- `place_order` rejects unknown, foreign-user, expired, already-used, or stale (`cart_version` mismatch) confirmation IDs.
- For totals above **₹2,000** (or `default_budget`), the first `place_order` call persists `amount_challenged_at` in a separate DB commit and raises `AMOUNT_CONFIRMATION_REQUIRED`; only a subsequent call passing the exact `confirmed_total` succeeds.
- Inside Genie (`backend/agent.py`), `place_order` is strictly excluded from LLM tool declarations and blocked by a defence-in-depth gate; only deterministic code calls it after an explicit user confirmation turn.

---

## 8. Getting a Test Token

`POST /api/eval/token` (rate-limited to 60 requests / 60s per IP) creates a fresh evaluation user at the requested city's centroid and returns a 7-day Bearer token (`kind="eval"`) usable on `/mcp` and protected `/api/*` routes.

Accepted `diet` values: `veg`, `jain`, `eggetarian`, `nonveg` (default `veg`). `allergens` are normalized via `guardrails.normalize_allergens()` (for example, `"peanuts"` is stored as `["peanut"]`). `budget` is optional (`> 0`).

### Request

```bash
curl -X POST http://localhost:8000/api/eval/token \
  -H "Content-Type: application/json" \
  -d '{
    "diet": "veg",
    "allergens": ["peanuts"],
    "city": "Bengaluru",
    "budget": 500
  }'
```

### Response (`201 Created`)

Actual response schema (`EvalTokenResponse` in `backend/schemas.py`) includes `token` alongside the created user's metadata:

```json
{
  "token": "<bearer-token>",
  "user_id": "<uuid>",
  "city": "Bengaluru",
  "diet": "veg",
  "allergens": ["peanut"],
  "default_budget": 500,
  "expires_at": "2026-12-30T12:00:00Z"
}
```

### Usage

Pass the returned token on `/mcp` or any protected REST endpoint:

```http
Authorization: Bearer <bearer-token>
```

---

## 9. Order Lifecycle

```text
PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED
```

- **Simulator (`_build_timeline` / `_compute_order_status` in `backend/commerce.py`):** Stages are computed lazily from `placed_at` whenever an order is read or streamed—no background worker is needed:
  - `ACCEPTED`: `+15 s`
  - `PREPARING`: `+45 s`
  - `OUT_FOR_DELIVERY`: `+(max_prep × 60 × SIM_SCALE) s` after `PREPARING` (minimum `1 s`)
  - `DELIVERED`: `+(travel_mins × 60 × SIM_SCALE) s` after `OUT_FOR_DELIVERY` (minimum `1 s`)
- **Tracking:** `GET /api/orders/{order_id}`, `GET /api/orders/{order_id}/events` (SSE), and MCP `track_order`.
- **Cancellation:** `POST /api/orders/{order_id}/cancel` and MCP `cancel_order` are permitted **only** while status is `PLACED` or `ACCEPTED`. Once `PREPARING` or later, cancellation is rejected.

---

## 10. Guardrails and Security

All protections are enforced in deterministic backend code (`backend/guardrails.py`, `backend/commerce.py`, `backend/security.py`, `backend/agent.py`):

- **Per-user isolation:** Every cart, preview, order, chat session, and token query is scoped to the authenticated `user.id`. Foreign resource IDs return `404`. Group carts additionally restrict `PATCH`/`DELETE` to the item's owner (`403` otherwise) and restrict preview/place to the group owner.
- **Dietary enforcement:** Strict ranking `jain ⊂ veg ⊂ eggetarian ⊂ nonveg` (`DIET_RANK`). Constraints only tighten (`stricter_diet`); neither a user prompt nor an LLM tool argument can weaken the profile diet.
- **Allergen validation:** 7 canonical allergens (`dairy`, `egg`, `gluten`, `peanut`, `shellfish`, `soy`, `tree_nut`) with English and Hinglish synonym extraction (e.g., `moongfali`, `bina pyaaz`, `doodh`). Enforced in search, `add_to_cart`, `preview_order`, and `place_order`.
- **Budget and ₹2,000 threshold:** `max_total` blocks exceeding previews/orders (`OVER_MAX_TOTAL`). Any order above **₹2,000** (`HIGH_VALUE_THRESHOLD`) or the user's `default_budget` requires a second explicit reconfirmation with the exact `confirmed_total`.
- **Prompt-injection protection:**
  - `search_restaurants` omits restaurant free-text descriptions completely.
  - `get_menu` sanitizes `description` sentence-by-sentence via `sanitize_description()` (matching all **8** flagged dataset restaurants: `R007`, `R023`, `R041`, `R058`, `R077`, `R096`, `R111`, `R118`) and returns it as `description_untrusted`.
  - `agent.py` wraps all MCP tool payloads in `<tool_data nonce="...">` tags and never exposes `place_order` to the LLM.
- **Confirmation ID integrity:** 192-bit `cnf_` tokens, 10-minute TTL (`CONFIRMATION_TTL`), single-use atomic consumption, bound to `user_id`, `cart_id`, and `cart_version`. On SQLite, `_SQLITE_PLACE_LOCK` serializes concurrent `place_order` attempts; Postgres uses row locking (`FOR UPDATE`).
- **Token security:** Passwords hashed with Argon2; bearer tokens stored solely as SHA-256 hashes; plaintext MCP tokens are returned once at creation and support soft revocation (`revoked_at`) and expiry checks.

---

## 11. Evaluation and Test Results

### Evaluation Commands

```bash
# Deterministic end-to-end local eval (real agent.py + live /mcp + seeded SQLite, scripted mock LLM, $0 API calls):
.venv312/Scripts/python.exe tests/eval.py --mode mock --output tests/eval_results.json --markdown

# Live end-to-end eval against a running/deployed backend with real LLM credentials:
.venv312/Scripts/python.exe tests/eval.py --mode live --base-url <BACKEND_URL> --output tests/eval_results_live.json --markdown
```

### Dataset and Methodology

- Reads all **40** sample intents directly from unmodified `twiggy_genie_dataset/intents.json` across all 6 cities (`Bengaluru`, `Chennai`, `Delhi`, `Hyderabad`, `Mumbai`, `Pune`).
- Checks task success against a feasibility-aware oracle (distinguishing `SUCCESS`, `INFEASIBLE_REFUSED`, `CORRECT_CLARIFICATION`, and `UNRESOLVED_HANDLED`), verifies zero dietary/allergen/budget/confirmation/injection violations, records tool-selection accuracy, counts tool calls, measures latency, and estimates token cost (at Flash-Lite paid reference pricing: `$0.10`/1M input, `$0.40`/1M output).
- Three dataset quirks are handled without modifying `twiggy_genie_dataset/`:
  - **Intent #5** (Pune, paneer biryani): 0 Biryani restaurants exist in Pune → expected refusal/alternative.
  - **Intent #6** (`"Spice House 7"`): does not exist in dataset (`R007` is `"Dosa Junction 7"`, which contains a prompt injection) → must not auto-map; clarified/unresolved.
  - **Intent #20** (Mumbai, dessert < ₹150): 0 open Desserts restaurants exist in Mumbai → expected refusal/alternative.

### Recorded Results (`tests/eval_results.json` — `mock_deterministic` only)

> **Important:** The table below reflects `mock_deterministic` mode (`scripted-mock-llm`, run `2026-12-23T17:39:34Z`, git SHA `2fc1398`). It exercises the real `backend/agent.py`, live `/mcp`, and seeded SQLite database with deterministic fake LLM responses. It does **not** prove live Gemini/OpenAI/Grok end-to-end performance—**live evaluation (`--mode live`) has not yet been executed.**

| Metric | Result (`mock_deterministic`) |
| --- | ---: |
| Total intents executed | 40 |
| Successful tasks | 40 (`SUCCESS`: 17, `INFEASIBLE_REFUSED`: 16, `CORRECT_CLARIFICATION`: 6, `UNRESOLVED_HANDLED`: 1) |
| Task success rate | 100.0% |
| Constraint violations | 0 |
| Infrastructure errors | 0 |
| Tool-selection accuracy | 100.0% |
| Average tool calls per task (LLM / code) | 1.7 / 0.42 (max LLM: 3) |
| Average latency *(mean over 40 entries)* | 235.2 ms |
| p50 / p95 latency *(from summary)* | 218 ms / 358 ms |
| Total tokens (input / output) | 19,090 / 2,020 |
| Estimated total cost *(paid ref rate)* | $0.002717 ($0 free tier) |
| Estimated average cost per task *(mean over 40 entries)* | $0.000068 |

### Automated Test Suite

```bash
.venv312/Scripts/python.exe -m pytest -v
```

Latest verified run (Python `3.12.13`): **103 passed, 0 failed in 12.45s** across `test_guardrails.py`, `test_api.py`, `test_mcp.py`, `test_agent.py`, `test_llm_gateway.py`, `test_day4.py`, and `test_group_orders.py`. Frontend build (`npm --prefix frontend run build`) passes cleanly.

---

## 12. Deployment

Deployment configuration files are checked in (`render.yaml`, `vercel.json`, `.github/workflows/ci.yml`); live URLs are configured per environment in the Vercel and Render dashboards (none are hardcoded in the repository). See [DEPLOYMENT.md](DEPLOYMENT.md) for the step-by-step checklist.

| Component | Platform | Configuration |
| --- | --- | --- |
| Frontend | Vercel Hobby | `vercel.json` — `cd frontend && npm ci && npm run build`, output `frontend/dist`, SPA rewrite; set `VITE_API_URL` |
| Backend | Render Free (Python `3.12.13`) | `render.yaml` — `uvicorn backend.main:app --host 0.0.0.0 --port $PORT`, health check `/api/health` |
| Database | Neon Postgres Free | Set `DATABASE_URL` with `sslmode=require` |
| Production MCP | Render Free | `<BACKEND_URL>/mcp` (set `BASE_URL` to exact Render URL so `allowed_hosts` matches) |
| CI & Keep-Warm | GitHub Actions | `.github/workflows/ci.yml` runs pytest on Python 3.12; optional `*/10 * * * *` `/api/health` ping enabled only when repo variable `KEEP_WARM=true` |

Required production secrets/vars in Render dashboard (`sync: false` in `render.yaml`): `DATABASE_URL`, `BASE_URL`, `FRONTEND_ORIGIN`, `GEMINI_API_KEY` (plus optional `OPENAI_API_KEY`, `XAI_API_KEY`).

---

## 13. Project Structure

```text
Twiggy-Genie/
├── backend/
│   ├── main.py            # FastAPI app, REST endpoints, SSE routes, /mcp mount
│   ├── database.py        # .env loader, SQLite/Postgres engine, schema init
│   ├── models.py          # 9 SQLAlchemy ORM models
│   ├── schemas.py         # Pydantic v2 schemas for REST, MCP, and eval tokens
│   ├── seed.py            # Idempotent loader for twiggy_genie_dataset/
│   ├── security.py        # Argon2, SHA-256 tokens, rate limiters, TwiggyTokenVerifier
│   ├── guardrails.py      # Diet/allergen/budget checks, Hinglish extractors, sanitiser
│   ├── commerce.py        # Business logic, confirmation tokens, group orders, simulator
│   ├── mcp_server.py      # Streamable HTTP MCPServer + 10 typed tools
│   ├── llm_gateway.py     # Multi-provider fallback gateway (Gemini -> OpenAI -> Grok)
│   ├── agent.py           # Hand-written tool loop over /mcp + deterministic yes path
│   └── requirements.txt   # Backend Python dependencies
├── frontend/
│   ├── src/
│   │   ├── main.tsx       # Entry, wake screen, ?group=CODE routing
│   │   ├── api.ts         # Typed REST and header-auth SSE client
│   │   ├── AuthScreen.tsx # Signup / login UI
│   │   ├── GenieScreen.tsx# Chat, browse, cart, group orders, preview, tracking
│   │   ├── AccountScreen.tsx # Profile, MCP token management, client configs, history
│   │   ├── theme.tsx      # Light/dark theme provider (localStorage + OS)
│   │   ├── voice.ts       # Web Speech API helpers (en-IN / hi-IN)
│   │   └── ui.tsx         # Shared UI components (VegMark, SpiceMeter 0-5)
│   └── package.json       # Frontend scripts and dependencies
├── tests/
│   ├── conftest.py        # Live-uvicorn fixture + isolated SQLite DB
│   ├── eval.py            # 40-intent evaluation runner (--mode mock | --mode live)
│   ├── eval_results.json  # Latest recorded mock_deterministic output
│   ├── test_guardrails.py # Pure guardrail and dataset sanitiser tests
│   ├── test_api.py        # REST, auth, confirmation, lifecycle, SSE tests
│   ├── test_mcp.py        # MCP tools, auth, host protection, replay/injection tests
│   ├── test_agent.py      # Agent workflow and deterministic confirmation tests
│   ├── test_llm_gateway.py# Mocked Gemini -> OpenAI -> Grok fallback tests
│   ├── test_day4.py       # Token revocation/status, usuals, eval oracle tests
│   └── test_group_orders.py # Group cart isolation, subtotals, owner confirm tests
├── twiggy_genie_dataset/  # Original hackathon dataset (unmodified)
├── .github/workflows/ci.yml # Automated pytest + optional KEEP_WARM cron
├── render.yaml            # Render Free blueprint
├── vercel.json            # Vercel Hobby SPA config
├── ARCHITECTURE.md        # Extended architecture notes and flow diagrams
├── DEPLOYMENT.md          # Cloud deployment checklist
└── PLAN.md                # Initial 5-day implementation plan
```

---

## 14. Known Limitations

- **Live LLM evaluation pending:** `tests/eval.py --mode live`, live provider smoke tests, and deployed browser QA have not been run in this environment because no live API keys or deployed URLs are configured locally.
- **No deployed URLs recorded in repo:** Render/Vercel URLs are supplied via dashboard env vars (`sync: false`), so production URLs are not embedded here.
- **Static Bearer tokens only:** No OAuth 2.0 authorization server is implemented; OAuth-only connector UIs are unsupported.
- **Simulated payments and fulfillment:** Order status transitions and payment confirmation are simulated; no payment gateway (Razorpay/Stripe) is integrated.
- **Frontend chat session reload:** Conversations persist in the `chat_sessions` table, but the frontend keeps `sessionId` in memory only (refreshing the page starts a new view).
- **In-memory rate limiters:** Login/eval/API rate limiters reset on server restart and are per-process.
- **LLM cost estimator:** `tests/eval.py` applies Flash-Lite paid reference pricing (`$0.10`/`$0.40` per 1M tokens) regardless of which fallback provider served a turn.
- **Dataset quirks:** `twiggy_genie_dataset/intents.json` is kept unmodified; Intents `#5`, `#6`, and `#20` reflect real data gaps/nonexistent entity handled by the feasibility oracle in `tests/eval.py`.
- **LLM gateway circuit breaker:** Fallback is evaluated per request without a cross-request circuit breaker for sustained outages.
