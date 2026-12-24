# AI Workflow API

A backend for developers who want to define multi-step jobs (HTTP calls, Claude prompts,
branches) in YAML, run them on a background worker, and watch each step finish over
Server-Sent Events.

![Live SSE progress for an async workflow run](docs/assets/sse-stream.gif)

The GIF is a local run of `service_health_pipeline`, which needs no LLM: 6 steps, of
which 5 run and 1 (the branch not taken) is skipped.

[![Tests](https://github.com/ChunkyTortoise/ai-workflow-api/actions/workflows/ci.yml/badge.svg)](https://github.com/ChunkyTortoise/ai-workflow-api/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/Python-3.12-blue?logo=python)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

## Quickstart

Needs Python 3.12 and Redis (`redis-server`, or Docker). No Anthropic key is needed for
this demo. There is no hosted demo.

```bash
git clone https://github.com/ChunkyTortoise/ai-workflow-api && cd ai-workflow-api
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env               # local settings, including AUTH_DISABLED=true
redis-server --daemonize yes --save ''   # or: docker run -d -p 127.0.0.1:6379:6379 redis:7-alpine
uvicorn app.main:app &             # API on :8000, docs at /docs
arq worker.worker.WorkerSettings & # background worker
python scripts/stream_demo.py      # register, run, stream progress
```

The same run by hand, with `curl` and `jq`:

```bash
curl -sX POST localhost:8000/api/v1/workflows -H 'Content-Type: application/json' \
  -d "$(jq -n --rawfile y workflows/service_health_pipeline.yaml '{yaml_content:$y}')"
# (409 if the demo script already registered it)
WF=$(curl -s localhost:8000/api/v1/workflows | jq -r '.[] | select(.name=="service_health_pipeline").id')
RUN=$(curl -sX POST localhost:8000/api/v1/runs/$WF/execute-async \
  -H 'Content-Type: application/json' -d '{"data":{}}' | jq -r .id)
curl -N localhost:8000/api/v1/runs/$RUN/stream
```

With Docker Compose instead: `cp .env.example .env && docker compose up`.

## Safe defaults

- Every `/api/v1` route needs an `X-API-Key` header matching `API_KEY`. With no key set,
  requests are refused unless `AUTH_DISABLED=true`, which `.env.example` sets for local
  use. `/health` and the mock `/demo` endpoint are open.
- The `http` node only calls public addresses. Loopback, private, link-local, reserved and
  cloud metadata addresses are refused unless the host is in `HTTP_ALLOWED_HOSTS`
  (`.env.example` lists `localhost:8000` for the demo). It connects to the address it
  checked, does not follow redirects, and caps response size (1,000,000 bytes) and time
  (30 s).
- In a URL, a placeholder at the very start supplies the base URL. Later ones are
  percent-encoded. Header placeholders reject line breaks.

## Workflows

```yaml
name: lead_qualification
trigger: {type: webhook, path: /triggers/lead_qualification}
steps:
  - id: qualify
    type: llm
    model: claude-sonnet-4-6
    prompt: "Return JSON with score (1-10) and summary. Lead: {trigger.body}"
  - id: check_qualified
    type: condition
    condition: "{qualify.parsed.score} >= 7"
    on_true: notify_sales
    on_false: send_nurture
  - {id: notify_sales, type: notify, channel: slack, message: "{qualify.parsed.summary}"}
  - {id: send_nurture, type: notify, channel: email, message: "Thanks for your interest."}
```

| Node | What it does |
|------|--------------|
| `trigger` | Passes the webhook body and headers (minus credentials) into the run |
| `llm` | Calls the Claude API; `parsed` holds the reply if it is JSON |
| `condition` | Compares two values (`>=`, `<=`, `>`, `<`, `==`, `!=`) and picks a branch |
| `http` | Makes an HTTP request, within the limits above |
| `notify` | **Stub.** Logs the message. No email, Slack message or webhook is sent |

Built in: `document_summary` (fetch, summarize, log the email it would send),
`lead_qualification` (score, then log a Slack or nurture message), `support_triage`
(triage, then log an escalation or queue message) and `service_health_pipeline` (the demo).
The first three need `ANTHROPIC_API_KEY`.

## API

| Method | Path | Description |
|--------|------|-------------|
| `POST`, `GET` | `/api/v1/workflows` | Register from `{"yaml_content": ...}`, or list |
| `GET`, `DELETE` | `/api/v1/workflows/{id}` | Detail or delete |
| `POST` | `/api/v1/runs/{workflow_id}/execute` | Run inside the request |
| `POST` | `/api/v1/runs/{workflow_id}/execute-async` | Queue for the worker, return the run id |
| `POST` | `/api/v1/runs/trigger/{path}` | Run by webhook path, inside the request |
| `GET` | `/api/v1/runs`, `/api/v1/runs/{run_id}` | List runs, or one run with its steps |
| `GET` | `/api/v1/runs/{run_id}/stream` | Progress events (replay, then follow) |

## Design choices and limits

```mermaid
graph LR
    C[Client] -->|execute-async| API[FastAPI]
    API -->|enqueue| R[(Redis: queue and event log)]
    R --> W[ARQ worker]
    W -->|append events| R
    W --> DB[(SQLite)]
    C -->|stream| API
    API -->|read log| R
```

**Why a queue.** The request returns at once, and a slow model call does not hold an API
connection open.

**Why a replay log and not only pub/sub.** Pub/sub drops messages sent while nobody is
subscribed, and this demo can finish before the client connects. The stream reads a Redis
list from the start, then checks it every 100 ms. The list expires 1 hour after the last
event. (The worker also publishes to a pub/sub channel that the API does not use.)

**If a worker dies mid-run.** ARQ keeps the job. Once its lock expires
(`JOB_TIMEOUT_SECONDS` + 40, so 340 s by default) a running worker starts the run again
from step 1. Steps that already finished run again, so anything with side effects has to be
safe to repeat. A finished run is not executed again. A run that times out or raises is
marked `failed`. After 5 attempts ARQ gives up and the run stays `running`.

**Not built.**
- Resuming from the last finished step, or a sweeper for stuck runs. A crash during
  `execute` or `trigger` leaves that run `running`.
- Real notification delivery.
- A shared database server. SQLite means the API and worker must share a disk, which the
  `render.yaml` blueprint does not provide. It has never been deployed.
- Per-user accounts or rate limits. There is one shared API key.
- The stream closes after 20 s without an event; reconnecting replays from the start.
- A missing value in a condition compares as 0, for example when a model reply is not JSON.
- Skipped steps are counted in progress but not stored with the run.

## Development

```bash
pytest tests/ --cov=app   # 241 tests, no Redis or API key needed; CI requires 75% coverage
ruff check app/
mypy app/ --ignore-missing-imports
```

Optional UI: `pip install -r requirements-ui.txt && streamlit run ui/app.py`.

## License

[MIT](LICENSE). Copyright (c) 2026 Cayman Roden
