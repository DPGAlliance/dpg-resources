# pidemo: a platform-independent LangChain + LangGraph service

A small HTTP service with two LLM use cases:

- `POST /summarize`: a single LangChain chain (prompt -> model -> parser).
- `POST /reports`: a LangGraph workflow that triages field reports. It
  branches on urgency and pauses high-urgency reports for human review. A
  paused report survives an application restart.

It is built so that no proprietary service is required to run it. Swapping
the model provider, the workflow state store or the tracing backend is a
configuration change, not a code change.

- Model: self-hosted [Ollama](https://ollama.com) by default (runs in compose).
- Workflow state: LangGraph checkpointers (open source): in-memory, SQLite or
  PostgreSQL (compose default).
- Tracing: a project-owned JSONL callback handler by default. Hosted LangSmith
  is opt-in.
- LangGraph is used as a library inside this FastAPI process. LangGraph
  Platform / Server / Studio are not used (see below).
- Domain and API code import only `langchain-core` and core `langgraph`
  modules (MIT). Vendor integrations and storage backends are resolved in one
  composition root (`src/pidemo/bootstrap.py`).

## Layout

```
src/pidemo/
  config.py                         Settings from env / .env
  bootstrap.py                      composition root: config -> model, checkpointer,
                                    callbacks -> use cases
  domain/summarize.py               summarize use case (LangChain chain)
  domain/triage/state.py            triage data types (graph state, classification)
  domain/triage/graph.py            triage workflow (LangGraph state graph)
  domain/triage/service.py          submit / get / review report threads
  adapters/persistence/checkpointer.py  memory | sqlite | postgres
  adapters/observability/local_log.py   JSONL tracing (default)
  adapters/observability/langsmith.py   hosted tracing (opt-in)
  api.py                            FastAPI routes
tests/                              fake chat model, no network
```

`tests/test_architecture.py` enforces the boundary: `domain/`, `api.py` and
`config.py` may import `langchain_core`, `langgraph.graph`, `langgraph.types`
and `langgraph.checkpoint.base`, and nothing else from LangChain, LangGraph,
LangSmith, model vendors or database drivers.

## The triage workflow

```
START -> classify -> (low)  summarize ----------------------------> finalize -> END
                  -> (high) draft_escalation -> human_review -> finalize -> END
```

- `classify` asks the model for structured output: `category` (health,
  education, protection, wash, other), `urgency` (low, high) and `language`.
- Low urgency: a short summary, and the report is `completed`.
- High urgency: an escalation note for a case officer, then `human_review`
  calls LangGraph's `interrupt()`. The run stops with status
  `awaiting_review` and its state is saved by the checkpointer.
- A reviewer approves, edits or rejects the draft. The run resumes from the
  saved state and ends as `completed` or `rejected`.

Each report is a LangGraph thread. Its `thread_id` is the report id in the
API.

| Route | Body | Result |
|---|---|---|
| `POST /reports` | `{"text": "..."}` | `{thread_id, status, classification, draft, final_text}` |
| `GET /reports/{thread_id}` | | same shape, current state; 404 if unknown |
| `POST /reports/{thread_id}/review` | `{"decision": "approve" \| "edit" \| "reject", "edited_text": "..."}` | same shape; 409 if not awaiting review |

### Model quality notes (`llama3.2:3b`)

On six synthetic reports (English and French), the default model got
category, urgency and language right in every case, both through
`langchain-ollama` and through `langchain-openai` against Ollama's
OpenAI-compatible endpoint. Two prompt details mattered:

- Field definitions are written into the classify prompt. Ollama uses the
  JSON schema only to constrain the output format; the model never sees the
  schema's field descriptions.
- `language` is the first field of `Classification`. When it came last, the
  model filled it with values such as "unknown" for English reports.

Escalation drafts sometimes still add details that are not in the report.
That is expected from a small model and is the reason high-urgency drafts go
to a human reviewer. A larger or hosted model is a configuration change.

## Run with docker compose

```sh
cp .env.example .env        # optional; defaults are the same
docker compose up -d        # ollama, one-shot model pull, postgres, app
```

The first start pulls the model (`llama3.2:3b`, about 2 GB) into the
`ollama` volume. CPU-only is fine, though each model call takes seconds.

Summarize:

```sh
curl -s localhost:8000/summarize -H 'content-type: application/json' \
  -d '{"text": "Long text to summarize...", "max_sentences": 2}'
```

Triage (the sample reports are synthetic):

```sh
# Low urgency: completes immediately.
curl -s localhost:8000/reports -H 'content-type: application/json' \
  -d '{"text": "The school in Kalda reopened this week after repairs to the roof. Attendance is back to normal and teachers asked for more textbooks."}'

# High urgency: pauses for review. Note the thread_id.
curl -s localhost:8000/reports -H 'content-type: application/json' \
  -d '{"text": "Two children, aged 7 and 9, have been missing from the Riverside camp since yesterday evening. Their mother reported it to the camp volunteers this morning."}'

curl -s localhost:8000/reports/<thread_id>
curl -s localhost:8000/reports/<thread_id>/review -H 'content-type: application/json' \
  -d '{"decision": "approve"}'
```

Traces (one line per model call, with the graph node name):

```sh
docker compose exec app cat /app/traces/llm.jsonl
```

### Durable human review

```sh
# 1. Submit the high-urgency report above; status is awaiting_review.
docker compose restart app
# 2. The paused report is still there and can be reviewed.
curl -s localhost:8000/reports/<thread_id>
curl -s localhost:8000/reports/<thread_id>/review -H 'content-type: application/json' \
  -d '{"decision": "approve"}'
```

Repeat with `CHECKPOINTER=memory docker compose up -d app`: after the
restart, `GET /reports/<thread_id>` returns 404. The workflow code is the
same; only the state store changed.

## Run locally

```sh
uv sync
uv run pytest
LLM_BASE_URL=http://localhost:11434 uv run pidemo   # needs a reachable Ollama
```

Locally the default checkpointer is SQLite (`data/checkpoints.sqlite`), so
no database server is needed.

## Dependency versions

Direct dependencies (including the provider extras and the dev group) are
pinned to exact versions in `pyproject.toml`, and `[tool.uv] add-bounds =
"exact"` makes `uv add` pin new ones the same way. `uv.lock` pins every
transitive dependency with hashes; Docker builds install with `--locked`.

Upgrades are explicit, because `uv lock --upgrade` cannot move past an exact
pin:

```sh
uv tree --outdated --depth 1         # direct dependencies with newer releases
uv add 'langgraph==<version>'        # upgrade one (updates pyproject + uv.lock)
uv add --optional openai 'langchain-openai==<version>'   # an extra
uv add --dev 'pytest==<version>'     # the dev group
uv run pytest
```

## Configuration

| Variable            | Default            | Notes                                         |
|---------------------|--------------------|-----------------------------------------------|
| `LLM_PROVIDER`      | `ollama`           | any `init_chat_model` provider whose package is installed |
| `LLM_MODEL`         | `llama3.2:3b`      | also the model pulled by `ollama-pull`        |
| `LLM_BASE_URL`      | compose: `http://ollama:11434` | set empty for a provider's own default |
| `LLM_TEMPERATURE`   | `0.0`              |                                               |
| `CHECKPOINTER`      | `sqlite` (compose: `postgres`) | `memory`, `sqlite`, or `postgres` |
| `SQLITE_PATH`       | `data/checkpoints.sqlite` | compose: `/app/data/...` (volume)      |
| `POSTGRES_URL`      | compose: the bundled `postgres` service | required for `CHECKPOINTER=postgres` |
| `TRACING`           | `local`            | `none`, `local`, or `langsmith`               |
| `TRACE_LOG_PATH`    | `traces/llm.jsonl` | compose: `/app/traces/llm.jsonl` (volume)     |
| `LANGSMITH_API_KEY` | unset              | required only for `TRACING=langsmith`         |
| `EXTRA`             | unset              | build arg: provider extra to install (`openai`, `anthropic`) |

The JSONL trace records provider, model, graph node, latency, token counts
and sizes. It never records prompt or completion text.

## Switching the model provider

Proprietary integrations are uv extras, not default dependencies. Switching is
"install the extra + set env vars":

```sh
# .env
EXTRA=openai
LLM_PROVIDER=openai
LLM_MODEL=gpt-4o-mini
LLM_BASE_URL=
OPENAI_API_KEY=sk-...

docker compose up -d --build
```

Locally: `uv sync --extra openai` (or `--extra anthropic` with
`LLM_PROVIDER=anthropic` and `ANTHROPIC_API_KEY`). The compose file still
starts Ollama; use `docker compose up app --no-deps` to skip it (with
`CHECKPOINTER=sqlite`, or a reachable `POSTGRES_URL`).

Ollama also serves an OpenAI-compatible API, so you can exercise the `openai`
integration with no external account:
`LLM_PROVIDER=openai LLM_BASE_URL=http://ollama:11434/v1 OPENAI_API_KEY=unused`.

The triage graph uses `with_structured_output`, which each integration maps to
its own mechanism (JSON schema for Ollama, tool or JSON schema for hosted
APIs). The graph code does not change.

## Switching the workflow state store

| `CHECKPOINTER` | Package | Use |
|---|---|---|
| `memory` | `langgraph` | tests, throwaway runs; lost on restart |
| `sqlite` | `langgraph-checkpoint-sqlite` | local development, one instance |
| `postgres` | `langgraph-checkpoint-postgres` | restarts and multiple instances |

All three are MIT-licensed. The PostgreSQL driver is `psycopg` (LGPL-3.0,
used as a library). Any service that speaks the PostgreSQL protocol works,
self-hosted or managed, by changing `POSTGRES_URL`. Tables are created at
startup.

## Enabling LangSmith (optional)

```sh
TRACING=langsmith
LANGSMITH_API_KEY=lsv2_...
# LANGSMITH_ENDPOINT / LANGSMITH_PROJECT are honored if set
```

`TRACING` is the only switch. At startup the app calls
`langsmith.configure(enabled=...)`, which overrides the `LANGSMITH_TRACING`
environment variable. A stray `LANGSMITH_TRACING=true`, or an API key left
in `.env`, does not send anything to LangSmith unless `TRACING=langsmith`.

Accounts in the EU region also need
`LANGSMITH_ENDPOINT=https://eu.api.smith.langchain.com`. Without it, uploads
fail with 403. Upload failures are logged by the app and do not fail
requests.

With tracing on, each graph invocation is one `triage` trace with a child
span per graph node. A high-urgency report produces two traces, the run up
to `human_review` and the resumed run after the review. Both carry the
report's `thread_id` in their metadata, so they can be found together.

## What about LangGraph Platform, Server and Studio?

LangGraph, the library, is MIT-licensed and is all this service needs. The
LangChain company also offers a runtime around it: LangGraph Server / Platform
(deployments, a Threads / Assistants / Runs HTTP API, cron jobs, a task
queue), Studio (a visual debugger), and the `langgraph.json` + `langgraph
dev` / `langgraph up` tooling. The server is not MIT-licensed. Hosting
deployments requires a paid LangSmith plan, and self-hosting it in production
has required a license key. Check the current terms before relying on it.

This service does not use any of that. It runs the compiled graph inside its
own FastAPI process and stores state with an open-source checkpointer. It
provides the parts of the runtime it needs itself: thread ids, the HTTP API,
and persistence.

The graph itself is not tied to that choice. `build_graph(model,
checkpointer)` returns a standard compiled graph, so a team that later wants
the Platform could point a `langgraph.json` at a small factory around it
without changing the domain code. This has not been tested here, because
deployments are not available on the free LangSmith plan.

### Why `langsmith` and `langgraph-sdk` are in `uv.lock`

`langchain-core` has a hard dependency on the `langsmith` SDK (MIT), and
`langgraph` depends on `langgraph-sdk` (MIT), the HTTP client for the
Platform server API. Neither package can be excluded. This service never
imports `langgraph-sdk`, and installing either SDK does not contact any
hosted service. Network calls to LangSmith happen only when
`TRACING=langsmith`. The hosted LangSmith and LangGraph Platform services are
proprietary. The SDKs are open source.
