# AegisAI

**Secure, Cost-Aware and Evaluation-Driven Agent Harness**

AegisAI is an independent AI infrastructure platform whose core product will be a
reusable agent harness. The first planned business use case is financial risk
analysis. P1-01 provides the project foundation and a liveness API; P1-02 adds
shared data contracts and typed errors; P1-03 adds fake generation and the first
OpenAI provider adapter behind a common async contract.

## Problem

AI applications need explicit boundaries for model access, context, tools,
execution, security, cost and evaluation. AegisAI will provide those reusable
capabilities without coupling business workflows to a particular LLM framework.
No cost optimization, security engine or agent execution is implemented yet.

## Architecture principles

- Modular monolith with a dedicated worker planned for background work.
- Framework-independent core; API and worker applications are composition roots.
- Explicit module boundaries, typed contracts and dependency injection.
- Security-first design and evaluation-driven development.
- Simple, testable implementations and local-first development.
- No premature microservices, unnecessary abstractions or secrets in source code.

BNPL_BIG_DATA remains a separate external platform responsible for data engineering,
streaming, batch processing and ML predictions. Future integration will use
controlled MCP tools or APIs. AegisAI does not import its code, access its database
or connect to it in this task.

## Planned modules

| Module | Package | Status |
| --- | --- | --- |
| LLM Gateway | `aegis.llm`, `apps.adapters.openai` | Partial: fake + first OpenAI adapter; streaming/retry/fallback planned |
| Prompt Engineering and Management | `aegis.prompts` | Planned |
| Advanced RAG | `aegis.rag` | Planned |
| MCP Gateway | `aegis.mcp` | Planned |
| Sandbox Execution | `aegis.sandbox` | Planned |
| Authorization and Policy Engine | `aegis.security` | Planned |
| Cache and Intelligent Model Router | `aegis.gateway` | Planned |
| Evaluation Framework | `aegis.evaluation` | Planned |
| Custom Agent Harness | `aegis.harness` | Planned |

## Current status

Version **0.1.0**, Phase 1, Tasks **P1-01**, **P1-02** and **P1-03** implemented.
Implemented: validated settings, a FastAPI application factory, `/health`,
shared contracts, typed errors, automated tests, development tooling and a
GitHub Actions workflow. See [shared contracts and error semantics](docs/contracts.md).
The LLM foundation has a deterministic fake and an OpenAI SDK adapter with offline
contract tests; see [provider usage and boundaries](docs/providers.md).
The other eight modules and worker contain package markers only. Prompt management
and agent execution remain planned. See [roadmap](docs/roadmap.md),
[architecture](docs/architecture.md) and [ADR 0001](docs/adr/0001-architecture.md).

Planning from the project charter: [MVP scope checklist](docs/scope-checklist.md)
and [scope-based test plan](docs/test-plan.md). These describe planned acceptance
and regression tests. P1-01/P1-02 tests and P1-03 provider contract tests are
implemented; the test plan records the remaining planned cases.

## Installation

Requirements: Python **3.12**, uv and a terminal. Windows 11 PowerShell is supported;
WSL2 is optional. No GPU or external service is needed. The project's
`.python-version` selects Python 3.12 even if the system `python` command is 3.11.

Install uv if needed (see the [official uv installation guide](https://docs.astral.sh/uv/getting-started/installation/)):

```powershell
winget install --id=astral-sh.uv -e
```

From the project root:

```powershell
uv python install 3.12
uv sync --locked
# Optional: create your local configuration once; do not overwrite an existing .env.
if (!(Test-Path .env)) { Copy-Item .env.example .env }
```

`uv sync --locked` installs the project and the default `dev` dependency group
from the generated `uv.lock`. The CI pins uv to 0.9.5, the version used for this
initialization. When intentionally changing dependencies, run `uv lock`, review the
lockfile and run the checks below. Never edit the lockfile by hand.

## Configuration

`aegis.core.config.Settings` loads constructor values, process environment variables,
`.env` in the working directory, then defaults (in that order). Keys are case
insensitive. Unknown `.env` keys are rejected to catch configuration typos; unrelated
process environment variables are ignored. Local `.env` files are ignored by Git.

| Environment variable | Default | Validation / purpose |
| --- | --- | --- |
| `APP_NAME` | `aegis-ai` | Nonempty service name |
| `APP_VERSION` | `0.1.0` | Nonempty version, used in health and OpenAPI |
| `APP_ENV` | `development` | `development`, `test`, `staging`, `production` |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL` |
| `API_HOST` | `127.0.0.1` | Nonempty host without whitespace |
| `API_PORT` | `8000` | Integer from 1 to 65535 |
| `OPENAI_API_KEY` | unset | Optional SecretStr; required only by the explicit OpenAI composition helper |

`APP_ENV` is metadata; it does not enable production security or alter behavior.
The startup command below passes host, port and log level from these settings to
Uvicorn. No external clients or service connections are created by configuration.

## Run the API locally

From the project root, this command uses all configured server settings:

```powershell
uv run python -c 'import uvicorn; from aegis.core.config import Settings; from apps.api.main import create_app; s = Settings(); uvicorn.run(create_app(s), host=s.api_host, port=s.api_port, log_level=s.log_level.lower())'
```

Alternatively, for development with reload and explicit server arguments:

```powershell
uv run uvicorn apps.api.main:app --reload --host 127.0.0.1 --port 8000
```

The Uvicorn CLI uses its own host, port and logging arguments; it does not
automatically read the application's `API_HOST`, `API_PORT` or `LOG_LEVEL`.
With the defaults, inspect [API docs](http://127.0.0.1:8000/docs) or run:

```powershell
Invoke-RestMethod http://127.0.0.1:8000/health
```

Expected HTTP **200**:

```json
{"status": "ok", "service": "aegis-ai", "version": "0.1.0"}
```

This endpoint reports application liveness only. It performs no checks of
databases, models, GPUs, providers or other external systems.

## Development checks

```powershell
uv sync --locked
uv run ruff check .
uv run ruff format --check .
uv run mypy aegis apps
uv run pytest -q
```

Use `uv run ruff format .` to format changes. Tests isolate environment variables
and `.env`, and use in-process ASGI/HTTPX MockTransport. Provider contract tests
exercise fake and real SDK translation without network, keys, GPU or database.
CI runs these same checks on pull requests and pushes to `main`
with read-only repository permissions and no service secrets.

## Current limitations

There is no second external provider, streaming, automatic retry/fallback,
prompt registry, RAG pipeline, MCP server, sandbox,
authentication, authorization, cache, router, evaluation framework, agent loop,
database integration, frontend or production deployment. The dedicated worker
is an architectural decision, not a runnable service. The API is for local
development; no production security or readiness guarantees are provided.
Empty tracked directories are reserved for future work, not implemented features.
OpenAI generation has been verified with mocked HTTP responses, not a live API call.
Action output uses JSON object mode plus local validation, not native strict JSON
Schema or tool execution. Request limits do not enforce a task-level USD budget.
