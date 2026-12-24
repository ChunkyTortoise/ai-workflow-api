# AI Workflow API

## Stack
FastAPI | SQLAlchemy | ARQ (async Redis queue) | Redis | SSE | Anthropic | Streamlit | Python

## Architecture
YAML-driven workflow engine with 5 node types: trigger / llm / condition / http / notify. ARQ worker processes jobs asynchronously; progress streamed via SSE. LLM steps need `ANTHROPIC_API_KEY` and fail without it.
- `app/main.py` — FastAPI entry point; `/demo` endpoint (no auth required)
- `worker/worker.py` — ARQ worker
- `ui/app.py` — Streamlit UI
- `workflows/` — YAML workflow definitions
- `X-API-Key` header required on every `/api/v1` route (unless `AUTH_DISABLED=true`)

## Deploy
Not yet deployed. Blueprint: `render.yaml`. Target: Render (2 services: API + worker).

## Test
```pytest tests/  # 243 tests```

## Key Env
ANTHROPIC_API_KEY, REDIS_URL, API_KEY, DATABASE_URL
