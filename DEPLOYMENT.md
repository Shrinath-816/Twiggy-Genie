# Deployment Guide (Zero-Cost Stack)

All services run on free tiers with **no paid plans** and **no secrets committed to git**.

## 1. Neon Postgres Free
1. Create a free Neon project with two branches:
   - `main` — production
   - `dev` — development & eval
2. Copy the **direct** connection string (append `?sslmode=require` if omitted).
   `backend/database.py` automatically normalizes `postgres://` / `postgresql://` to `postgresql+psycopg://`, enforces `sslmode=require`, and sets `pool_size=3`, `pool_pre_ping=True`, `pool_recycle=240`.
3. Startup creates missing tables and adds nullable columns automatically (`create_all()` + `ensure_columns()`). It seeds `twiggy_genie_dataset/` only if `restaurants` is empty.

## 2. Render Free (Backend + MCP + Agent)
1. Connect this GitHub repository on Render and apply [`render.yaml`](render.yaml) (native Python 3.12, no Docker).
2. Set the secret/environment values in the Render dashboard:
   - `DATABASE_URL`: Neon `main` branch direct URL with `sslmode=require`
   - `BASE_URL`: your Render public URL (e.g. `https://twiggy-genie-api.onrender.com`) — **required** so `TransportSecuritySettings.allowed_hosts` prevents HTTP 421 errors on `/mcp`
   - `FRONTEND_ORIGIN`: your Vercel URL (e.g. `https://twiggy-genie.vercel.app`) — exact origin, no wildcard
   - `GEMINI_API_KEY`: free-tier AI Studio key (used starting Day 3)
3. Verify after deploy:
   - `GET <BASE_URL>/api/health` returns `{"status":"ok"}` (no DB hit)
   - `GET <BASE_URL>/api/health?deep=1` returns `{"status":"ok","db":"ok"}`
   - `TWIGGY_BASE_URL=<BASE_URL> python -m pytest tests/test_mcp.py`

## 3. Vercel Hobby (Frontend — deployed starting Day 3)
1. Import the repo into Vercel with root directory `frontend/` (or use [`vercel.json`](vercel.json)).
2. Set `VITE_API_URL=<BASE_URL>`.

## 4. Keep-Warm (Judging Window Only)
GitHub Actions includes a `keep-warm` job in [`.github/workflows/ci.yml`](.github/workflows/ci.yml).
- Disabled by default.
- To enable during judging: set GitHub repo variables `KEEP_WARM=true` and `BACKEND_HEALTH_URL=<BASE_URL>/api/health`.
- Remove `KEEP_WARM` after judging to stay within Render Free's 750 hours/month.

## 5. Connecting MCP Clients
First obtain a bearer token from `Account → MCP Tokens` or `POST /api/eval/token`:

- **MCP Inspector:** Transport `Streamable HTTP`, URL `<BASE_URL>/mcp`, header `Authorization: Bearer <TOKEN>`.
- **Cursor (`~/.cursor/mcp.json`):**
  ```json
  {
    "mcpServers": {
      "twiggy": {
        "url": "<BASE_URL>/mcp",
        "headers": {
          "Authorization": "Bearer <TOKEN>"
        }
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
        "args": [
          "mcp-remote",
          "<BASE_URL>/mcp",
          "--header",
          "Authorization:${TWIGGY_AUTH}"
        ],
        "env": {
          "TWIGGY_AUTH": "Bearer <TOKEN>"
        }
      }
    }
  }
  ```
