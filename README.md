# Twiggy Genie

A safety-first, zero-cost AI food-ordering platform built for **India AI Open Hackathon**.

Twiggy Genie combines three pieces inside a single FastAPI service:
1. A **Commerce REST API** (`/api/*`) with server-enforced diet, allergen, budget, and confirmation guardrails.
2. A **remote MCP server** (`/mcp`, Streamable HTTP, per-user Bearer auth, 10 typed tools) compatible with MCP Inspector, Cursor, and Claude Desktop.
3. **Genie**, a web AI ordering agent (`/api/chat` SSE) powered by a hand-written tool-calling loop routed through a centralized **Multi-Provider LLM Fallback Gateway** (`Gemini → OpenAI → Grok`) that drives the *same* `/mcp` tools—with `place_order` kept strictly out of the LLM's hands.

---

## Problem Statement

LLM-powered ordering agents can skip confirmations, hallucinate items, ignore dietary allergies, or fall for prompt injections embedded in restaurant descriptions. Twiggy Genie enforces every safety rule **in deterministic server code** so neither a confused model nor a hostile third-party MCP client can place an unsafe or unconfirmed order.

## Key Features

- **Per-user Auth & Ownership:** Argon2 password hashing, opaque SHA-256 bearer tokens (`session`, `mcp`, `eval`), soft revocation with `active`/`expired`/`revoked` status, strict cross-user isolation (404 on foreign resources).
- **Commerce & Catalogue:** 120 restaurants and 3,000 dishes across 6 cities (Bengaluru, Chennai, Delhi, Hyderabad, Mumbai, Pune), Haversine ETA, `spice_level` **0–5**, closed-restaurant blocking (`is_open=false`), overnight `open_hours` support, lazy order lifecycle simulator (`PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED` / `CANCELLED`), and real-time SSE tracking.
- **Guardrails in Code:** Diet matrix (`jain ⊂ veg ⊂ eggetarian ⊂ nonveg`), 7-allergen vocabulary with English/Hinglish synonyms, tighten-only merging, `max_total` enforcement, two-step confirmation above **₹2,000** (or `default_budget`) with persisted `amount_challenged_at`, single-use 192-bit `cnf_` confirmation IDs bound to `user_id` + `cart_id` + `cart_version` + 10 min expiry, and sentence-level prompt-injection sanitisation across all 8 flagged restaurants.
- **Remote MCP Server (`/mcp`):** Official `mcp==2.4.0` Streamable HTTP with `TokenVerifier`, `TransportSecuritySettings` host protection (prevents HTTP 421), RFC 9728 metadata, and 10 typed tools.
- **Genie Agent (`/api/chat` SSE):** Hand-written loop (no LangChain/LangGraph), prefetches profile & cart to conserve free-tier quota, wraps tool outputs in `<tool_data nonce="...">` tags, handles pure `"yes"` / `"haan"` deterministically with **0 LLM calls**, and degrades gracefully if all providers fail.
- **Multi-Provider LLM Fallback Gateway (`backend/llm_gateway.py`):**
  - Strict execution priority on every request: **Google Gemini** (primary) → **OpenAI** (first fallback) → **xAI Grok** (second fallback).
  - Automatically switches providers on quota exhaustion, rate limits (429), timeouts, connection/network failures, 5xx errors, or provider auth/config errors (without retrying invalid credentials).
  - Centralized provider management with normalized responses and secret-scrubbed logs—**no frontend changes required**.
  - Unconfigured fallback providers are skipped cleanly; graceful error returned when all configured providers are unavailable.
- **React 19 Web App:** 3-pane desktop / tabbed mobile UI with saffron theme, **dark mode** (OS-aware + `localStorage`), server-wake banner, Account screen (profile edit, MCP tokens + client configs, full order history), **G2 Usuals** welcome card, **G3 Tracking** updates in chat, **Group Orders** (`?group=CODE` with per-participant guardrails & individual subtotals), and **native Web Speech voice** input/output (`en-IN` / `hi-IN`).
- **Works Without the LLM:** Browse, Cart, Preview, Confirm, and Track all operate directly over REST.

---

## Technology Stack (Zero-Cost)

| Layer | Technology |
| --- | --- |
| Frontend | React 19, Vite 7, TypeScript, Tailwind CSS v4, `lucide-react`, `react-markdown` (Vercel Hobby) |
| Backend | Python 3.12.13, FastAPI, Uvicorn, SQLAlchemy 2, `psycopg[binary]`, `argon2-cffi` (Render Free) |
| Database | SQLite (local/tests), Neon Postgres Free (production) |
| MCP | Official Python SDK `mcp==2.4.0` (Streamable HTTP) |
| LLM Gateway | Centralized fallback: `google-genai` (`gemini-3.5-flash-lite`) → `openai` (`gpt-6-luna`) → xAI Grok (`grok-4.7`) |
| Voice | Browser Web Speech API (`SpeechRecognition` & `speechSynthesis`) |
| Testing & CI | `pytest`, `httpx2`, GitHub Actions |

---

## Repository Structure

```text
twiggy-genie/
├── backend/
│   ├── main.py          # FastAPI app, lifespan, CORS, REST routes, SSE, /mcp mount
│   ├── database.py      # Stdlib .env loader, SQLite/Neon engine, additive ensure_columns()
│   ├── models.py        # 9 SQLAlchemy tables
│   ├── schemas.py       # Shared Pydantic v2 schemas (REST + MCP + dataset validation)
│   ├── seed.py          # Idempotent importer reading twiggy_genie_dataset/
│   ├── security.py      # Argon2, SHA-256 tokens, rate limiters, MCP TwiggyTokenVerifier
│   ├── guardrails.py    # Pure safety functions, Hinglish extractors, injection sanitiser
│   ├── commerce.py      # Single business-logic choke point
│   ├── mcp_server.py    # MCPServer + 10 typed tools (Streamable HTTP)
│   ├── llm_gateway.py   # Centralized Gemini -> OpenAI -> Grok fallback gateway
│   ├── agent.py         # Hand-written tool loop over /mcp + deterministic yes path
│   └── requirements.txt
├── frontend/
│   ├── src/
│   │   ├── main.tsx          # Wake screen, ?group=CODE parsing, screen routing
│   │   ├── api.ts            # Typed REST + header-auth SSE client
│   │   ├── theme.tsx         # Light/dark toggle + localStorage persistence
│   │   ├── voice.ts          # Native Web Speech helpers (en-IN / hi-IN)
│   │   ├── ui.tsx            # Reusable primitives (VegMark, SpiceMeter 0–5, etc.)
│   │   ├── AuthScreen.tsx    # Login / signup with /api/meta options
│   │   ├── GenieScreen.tsx   # Chat + Browse + Cart/Group + Tracking
│   │   └── AccountScreen.tsx # Profile, MCP tokens & client configs, order history
│   └── package.json
├── tests/
│   ├── conftest.py           # Live-uvicorn fixture + temp SQLite DB
│   ├── test_guardrails.py    # Pure guardrail & dataset sanitiser tests
│   ├── test_api.py           # REST, auth, confirmation, lifecycle, SSE tests
│   ├── test_mcp.py           # MCP tools, auth, 421, traps, replay/concurrency attacks
│   ├── test_agent.py         # Fake-LLM agent tests against real live /mcp
│   ├── test_llm_gateway.py   # Mocked Gemini -> OpenAI -> Grok fallback gateway tests
│   ├── test_day4.py          # Token status/revocation, usuals is_open, eval oracle
│   ├── test_group_orders.py  # Group cart isolation, subtotals, owner confirmation
│   ├── eval.py               # 40-intent eval suite (--mode mock | --mode live)
│   └── eval_results.json     # Generated evaluation output
├── twiggy_genie_dataset/     # Official hackathon dataset (unmodified)
├── .github/workflows/ci.yml  # Python 3.12 pytest + optional KEEP_WARM cron
├── render.yaml               # Render Free blueprint
├── vercel.json               # Vercel Hobby SPA config
├── DEPLOYMENT.md             # Cloud setup checklist
├── ARCHITECTURE.md           # Deep technical architecture & Mermaid diagrams
└── PLAN.md                   # Original 5-day build plan
```

---

## Local Installation & Setup

### Prerequisites
- Python **3.12** (tested on `3.12.13`)
- Node.js **20+** & npm (tested on Node `v24.21.0`)

### 1. Backend
```bash
uv venv --python 3.12 .venv312
uv pip install --python .venv312/Scripts/python.exe -r backend/requirements.txt
cp .env.example .env
# Edit .env to set GEMINI_API_KEY (optional for browsing/cart/MCP without AI chat)
```

Start the backend (auto-creates tables and seeds from `twiggy_genie_dataset/` if empty):
```bash
.venv312/Scripts/python.exe -m uvicorn backend.main:app --reload --port 8000
```

Manual seed (optional):
```bash
.venv312/Scripts/python.exe -m backend.seed
```

### 2. Frontend
```bash
npm --prefix frontend install
cp frontend/.env.example frontend/.env
npm --prefix frontend run dev
```

Production build:
```bash
npm --prefix frontend run build
```

---

## Environment Variables

Only the variables actually read by the codebase are listed below:

| Variable | Where | Default / Example | Purpose |
| --- | --- | --- | --- |
| `APP_ENV` | Backend | `development` / `production` | Refuses `seed --reset` in `production` |
| `DATABASE_URL` | Backend | `sqlite:///./twiggy.db` | SQLite locally or Neon Postgres direct URL (`sslmode=require`) |
| `BASE_URL` | Backend | `http://localhost:8000` | Public backend origin; populates MCP `allowed_hosts` & `resource_server_url` |
| `FRONTEND_ORIGIN` | Backend | `http://localhost:5173` | Exact CORS origin (no wildcard) |
| `DATASET_DIR` | Backend | `twiggy_genie_dataset` | Dataset path (kept unmodified) |
| `ENFORCE_OPEN_HOURS` | Backend | `false` | Optional IST `open_hours` check (handles `18:00-02:00` wraparound) |
| `SIM_SCALE` | Backend | `1.0` | Scales order simulator prep/travel durations |
| `LLM_RPM` | Backend | `15` | In-process Gemini rate-limit pacing |
| `LLM_TIMEOUT_SECONDS` | Backend | `30` | Per-provider request timeout in seconds |
| `GEMINI_API_KEY` | Backend | *(empty)* | **Primary LLM (mandatory for AI chat):** Google Gemini API key |
| `GEMINI_MODEL` | Backend | `gemini-3.5-flash-lite` | Configurable Gemini model |
| `OPENAI_API_KEY` | Backend | *(empty)* | **Optional Fallback 1:** OpenAI API key (skipped if unset) |
| `OPENAI_MODEL` | Backend | `gpt-6-luna` | Configurable OpenAI model |
| `XAI_API_KEY` | Backend | *(empty)* | **Optional Fallback 2:** xAI Grok API key (skipped if unset) |
| `GROK_MODEL` | Backend | `grok-4.7` | Configurable xAI Grok model |
| `INTERNAL_MCP_URL` | Backend | *(auto-derived)* | Optional override for Genie's self-connection to `/mcp` |
| `LOG_LEVEL` | Backend | `INFO` | Backend & MCP log level |
| `ORDER_SSE_POLL_SECONDS` | Backend | `1.0` | SSE polling interval for `/api/orders/{id}/events` |
| `VITE_API_URL` | Frontend | `http://localhost:8000` | Backend origin used by the React SPA |

> **Configuring in Render:** Add `GEMINI_API_KEY` (and optional `OPENAI_API_KEY` / `XAI_API_KEY`) as secret environment variables in the Render dashboard (`sync: false` in `render.yaml`). Never commit real keys or example secrets to git. Missing optional fallback credentials do not prevent the backend from starting.

## Reliability

Routing every chat completion through `backend/llm_gateway.py` removes the single-provider failure mode of relying solely on Gemini's free tier. Every new request still tries **Gemini → OpenAI → Grok** in strict priority order, switching immediately on retryable provider errors (429/quota, timeouts, connection errors, 5xx) and skipping unconfigured fallback providers. This improves application availability and reduces dependency on any single provider—though it does not guarantee zero downtime if all configured providers or the hosting platform are simultaneously unavailable. Even if every LLM provider fails, Browse, Cart, Preview, Confirm, and Track remain fully functional over REST.

---

## Connecting MCP Clients

1. Sign in to the web app → **Account → MCP Tokens → Create token** (shown once), or call `POST /api/eval/token` for a test user.
2. Connect using Streamable HTTP with `Authorization: Bearer <TOKEN>`:
   - **MCP Inspector:** `npx @modelcontextprotocol/inspector` → Transport `Streamable HTTP`, URL `<BASE_URL>/mcp`, header `Authorization: Bearer <TOKEN>`.
   - **Cursor (`~/.cursor/mcp.json`):**
     ```json
     {
       "mcpServers": {
         "twiggy": {
           "url": "<BASE_URL>/mcp",
           "headers": { "Authorization": "Bearer <TOKEN>" }
         }
       }
     }
     ```
   - **Claude Desktop:**
     ```json
     {
       "mcpServers": {
         "twiggy": {
           "command": "npx",
           "args": ["mcp-remote", "<BASE_URL>/mcp", "--header", "Authorization:${TWIGGY_AUTH}"],
           "env": { "TWIGGY_AUTH": "Bearer <TOKEN>" }
         }
       }
     }
     ```

The Account screen generates these snippets automatically with one-click copy.

---

## Testing & Evaluation

Run the full backend test suite (live uvicorn fixture + temp SQLite DB + real `/mcp` client):
```bash
.venv312/Scripts/python.exe -m pytest -v
```

Run the MCP tests against a deployed Render URL:
```bash
TWIGGY_BASE_URL=https://your-service.onrender.com .venv312/Scripts/python.exe -m pytest tests/test_mcp.py
```

Run the 40-intent evaluation suite:
```bash
# Deterministic mode (real agent.py + real live /mcp, scripted mock LLM, $0 API calls):
.venv312/Scripts/python.exe tests/eval.py --mode mock --output tests/eval_results.json --markdown

# Live Gemini mode (resumable, paced at 15 RPM):
.venv312/Scripts/python.exe tests/eval.py --mode live --base-url https://your-service.onrender.com --output tests/eval_results_live.json --markdown
```

### Latest Local Evaluation Summary (`mock_deterministic`)
- **Total intents:** 40 (feasibility-aware oracle handles data gaps for Intent #5 Pune paneer biryani, Intent #20 Mumbai dessert, and unresolved restaurant `"Spice House 7"` for Intent #6 without auto-mapping to `R007`)
- **Passed / Failed:** 40 / 0 (`100.0%`)
- **Safety violations:** 0
- **Tool-selection accuracy:** `100.0%`

---

## Group Orders & Voice

- **Group Orders:** Click the **Share** icon in the Cart pane to generate a group code and copyable `/?group=CODE` link. Each authenticated participant adds/edits/removes **only their own items** (403 on modifying another participant's line), with their own diet/allergen guardrails enforced. The cart displays individual subtotals and the group total; **only the group owner** can preview and place the final order via the deterministic confirmation flow.
- **Voice:** Uses native browser `SpeechRecognition` (`en-IN` / `hi-IN`) to fill the chat input box for review before sending, and `speechSynthesis` for read-aloud controls on assistant messages (skipping traces/errors). When unsupported, text chat works normally.

---

## Deployment

See [DEPLOYMENT.md](DEPLOYMENT.md) for the complete Render Free + Neon Postgres Free + Vercel Hobby checklist.

- **Cold Starts:** Render Free spins down after 15 min idle (~60 s wake-up). The UI displays a branded wake screen on `/api/health` retries.
- **Keep-Warm (Judging Window Only):** `.github/workflows/ci.yml` includes a `*/10 * * * *` cron job that pings `/api/health` (no DB hit, preserves Neon CU-hours) **only when repo variable `KEEP_WARM=true`**. Leave it disabled outside the judging window. Note that scheduled GitHub Actions jobs can be delayed or skipped under load.

---

## Known Limitations

- Live Gemini evaluation (`--mode live`), cloud deployment (Render/Neon/Vercel), and interactive browser QA require external credentials/services and have not been run in the local offline environment.
- Static bearer tokens are used (no OAuth authorization server), so OAuth-only connector UIs are out of scope.
- `intents.json` contains three dataset quirks (`#5` missing Pune paneer biryani, `#6` nonexistent `"Spice House 7"`, `#20` missing Mumbai dessert); `twiggy_genie_dataset/` is kept unmodified and these are handled honestly by the feasibility oracle in `tests/eval.py`.
