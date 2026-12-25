# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

Market Intelligence Engine (MIE) — a Python system that monitors Telegram seller groups, identifies relevant questions via LLM classification, generates expert draft answers, and publishes them after human approval. All content is in Russian.

**Hard constraint:** Nothing is published without explicit owner approval (human-in-the-loop).

## Tech Stack

- **Python 3.12+**, async-first (`asyncio` throughout)
- **Telethon** — Telegram user account (listening + publishing)
- **aiogram 3.x** — Telegram bot (approval flow, admin commands)
- **Amazon Bedrock** — LLM via `boto3` (Haiku for classification, Sonnet for generation)
- **SQLAlchemy 2.0** + `asyncpg` — async ORM with repository pattern
- **Celery** + Redis — task queue (`-P solo` pool, `asyncio.run()` bridge per task)
- **FastAPI** — health/metrics endpoint only
- **PostgreSQL 15** + pgvector — persistent storage
- **uv** — package manager

## Commands

```bash
uv sync                              # Install dependencies
ruff check src/                      # Lint
ruff format src/                     # Format
mypy src/                            # Type check
pytest tests/                        # Run all tests
pytest tests/unit/test_filters.py    # Run a single test file
pytest -k "test_keyword"             # Run tests matching name
alembic upgrade head                 # Apply DB migrations
alembic revision --autogenerate -m "description"  # Create migration
docker compose up -d                 # Start all services
python -m mie.listener               # Run listener standalone
python -m mie.bot                    # Run bot standalone
python -m mie.api                    # Run API standalone
celery -A mie.tasks worker -l info -P solo  # Run Celery worker
```

## Architecture

### Container Model (7 Docker services)

The `listener` container owns the **sole Telethon session** — it handles all user-account Telegram I/O (ingestion, publishing, backfill). No other container may use Telethon directly. Communication:

- **listener → worker**: Celery task dispatch via Redis broker
- **worker → owner**: Direct Bot API call (`aiogram.Bot.send_message`, stateless HTTP)
- **bot → listener**: Redis pub/sub channel `mie:publish` (approved drafts)
- **worker → listener**: Redis pub/sub channel `mie:backfill` (history download requests)

### Package Dependency Rules

```
settings ◄── everything
db       ◄── processing, publisher, analyzer, bot, tasks
llm      ◄── processing, analyzer
listener ──► tasks (dispatches only)
bot      ──► tasks (dispatches only)
tasks    ──► processing, publisher, analyzer
```

**Forbidden imports:** `listener` must never import from `bot`; `bot` must never import from `listener`.

### Message Processing Pipeline (single Celery task, sequential steps)

1. Keyword filter (in-memory, no I/O)
2. Anti-spam rules (DB checks)
3. Thread context fetch (DB query for up to 5 parent messages)
4. Relevance scoring (Haiku LLM — cheap, ~0.5s)
5. Full context build (group metadata + optional RAG)
6. Draft generation (Sonnet LLM — expensive, ~3-5s)
7. Save draft + notify owner via Bot API

Thread context is fetched *before* relevance scoring (FR-7 requires thread context as classifier input). RAG queries happen *after* scoring to avoid cost on irrelevant messages.

### Celery-Async Bridge (ADR-6)

Worker uses `-P solo` (single-threaded). Each task calls `asyncio.run(async_handler())`. This is necessary because asyncpg cannot survive forking (prefork pool incompatible).

### Draft Status vs Approval Action

`drafts.status` tracks lifecycle state: `pending` → `queued` / `editing` → `published` / `ignored`. `drafts.approval_action` records the owner's decision (`publish`/`edit`/`ignore`). These are separate because a draft can have `approval_action='publish'` while `status='queued'` (rate-limited).

## Database Connection

All DB connections require **SSL with the RDS CA certificate**. The cert file lives at `certs/rds-ca.pem` (repo root). Connection strings must include `sslmode=require` and `sslrootcert=certs/rds-ca.pem`. Example `DATABASE_URL`:

```
postgresql+asyncpg://user:pass@host:5432/dbname?ssl=require&sslrootcert=certs/rds-ca.pem
```

For `psql` CLI access:

```bash
psql "host=... port=5432 dbname=... user=... password=... sslmode=require sslrootcert=certs/rds-ca.pem"
```

## Key Design Decisions

- **Two LLM models**: Haiku for classification (~10x cheaper), Sonnet for draft generation. ~90% of messages are filtered before reaching Sonnet.
- **Rate limiting**: quiet hours (23:00–07:00 Moscow time), per-group daily limit (default 5), global 10-min interval, random delay (30–120s) before each publish.
- **Runtime config**: thresholds and prompts stored in `config` DB table, cached in memory with 60-second TTL. Changeable via bot commands without restart.
- **Circuit breaker**: 5 consecutive LLM failures in 2 min → open circuit → 5 min cooldown → half-open retry.

## Code Style & Testing

- **Ruff**: line-length 99, target Python 3.12. `RUF001` is suppressed in files containing Russian text (prompts, test assertions).
- **mypy**: strict mode with `pydantic.mypy` plugin.
- **pytest-asyncio**: `asyncio_mode = "auto"` — async test functions are collected automatically, no `@pytest.mark.asyncio` needed.
- **Integration tests** (`tests/integration/`) use `testcontainers` to spin up a real PostgreSQL 15 container. The `session` fixture rolls back and cleans all tables between tests.

## Reference Documents

- `docs/SRS-v1.md` — functional requirements (FR-1 through FR-35)
- `docs/architecture.md` — component design, data flows, ADRs (ADR-1 through ADR-6)
- `docs/tasks/` — phased development plan (9 phases, 60 tasks)

## Claude Code Model Workflow

The project is configured (`.claude/settings.json`) with the `opusplan` model:

- **Planning & design** — Opus 5.5. Enter plan mode (Shift+Tab) for any non-trivial task; Opus
  produces the plan/design.
- **Implementation & tests** — Sonnet 5.6. After the plan is approved, execution switches to
  Sonnet automatically. The `implementer` subagent (Sonnet) can also be delegated to.
- **Review** — Opus 5.5. After implementing, run the `reviewer` subagent (`.claude/agents/reviewer.md`)
  on the diff before committing, and address its findings.

Model aliases resolve via `ANTHROPIC_DEFAULT_OPUS_MODEL` / `ANTHROPIC_DEFAULT_SONNET_MODEL`
(set in user settings for Bedrock).
