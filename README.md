# Market Intelligence Engine (MIE)

A system that monitors Telegram seller groups, identifies relevant questions via LLM classification, generates expert draft answers, and publishes them after human approval. All content is in Russian.

**Hard constraint:** nothing is published without explicit owner approval (human-in-the-loop).

## How It Works

```
Telegram group message
    │
    ▼
 Listener (Telethon) ──► Celery worker
                            │
                    1. Keyword filter
                    2. Anti-spam check
                    3. Thread context fetch
                    4. Relevance scoring (Haiku — cheap)
                    5. Context build + RAG
                    6. Draft generation (Sonnet — expensive)
                            │
                            ▼
                   Owner gets notification
                   [Publish] [Edit] [Ignore]
                            │
                            ▼
                   Rate limiter + Listener publishes
```

~90% of messages are filtered before reaching the expensive Sonnet model.

## Architecture

Eight Docker services orchestrated via `docker compose`:

| Service | Role |
|---------|------|
| **postgres** | PostgreSQL 15 + pgvector |
| **redis** | Celery broker, pub/sub, caching |
| **migrate** | Runs `alembic upgrade head` once, then exits |
| **listener** | Sole Telethon session — ingests messages, publishes drafts, handles backfill |
| **bot** | aiogram 3.x — owner approval flow, admin commands |
| **worker** | Celery `-P solo` — runs processing pipeline, LLM calls |
| **beat** | Celery beat — periodic tasks |
| **api** | FastAPI — `/health` and `/metrics` endpoints (port 8099) |

**Inter-service communication:**

- listener → worker: Celery task dispatch via Redis
- worker → owner: Bot API call (stateless HTTP)
- bot → listener: Redis pub/sub `mie:publish`
- worker → listener: Redis pub/sub `mie:backfill`

## Prerequisites

- Docker and Docker Compose
- Python 3.12+ with [uv](https://github.com/astral-sh/uv) (for local dev / session bootstrap)
- Telegram API credentials from [my.telegram.org](https://my.telegram.org)
- A Telegram bot created via [@BotFather](https://t.me/BotFather)
- AWS credentials configured for Amazon Bedrock access (Claude models)

## Setup

### 1. Clone and configure environment

```bash
cp .env.example .env
```

Edit `.env` and fill in required values:

```bash
# Required — get from my.telegram.org
TELEGRAM_API_ID=12345678
TELEGRAM_API_HASH=abcdef1234567890abcdef1234567890

# Required — get from @BotFather
BOT_TOKEN=123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11

# Required — your personal Telegram user ID (the bot will only respond to this ID)
OWNER_TELEGRAM_ID=987654321

# Required — pick a strong password, then use it in DATABASE_URL below
POSTGRES_PASSWORD=your_secure_password
DATABASE_URL=postgresql+asyncpg://mie:your_secure_password@postgres:5432/mie
```

The remaining variables have sensible defaults. See `.env.example` for the full list.

### 2. Bootstrap Telegram session

The listener uses a Telegram user account (not the bot) to read group messages and publish replies. You must authenticate once before the first deploy:

```bash
uv sync
python scripts/auth_telegram.py
```

This starts an interactive flow — enter your phone number and the code Telegram sends you. The session file is saved to `sessions/mie_session.session`.

### 3. Start services

```bash
docker compose up -d
```

The `migrate` service runs Alembic migrations automatically on startup. All other services wait for it to finish before starting.

### 4. Verify

```bash
# All services should be running (migrate will show "exited (0)")
docker compose ps

# Health check — should return {"status": "healthy"}
curl http://localhost:8099/health
```

Check listener logs to confirm connection:

```bash
docker compose logs listener --tail 50
```

You should see `Listener started, waiting for signals...`.

## First-Time Configuration

All configuration is done through the Telegram bot. Open a chat with your bot and use these commands.

### Add keywords

Keywords determine which messages get processed. Only messages containing at least one keyword pass the first filter.

```
/keywords add wildberries
/keywords add маркетплейс
/keywords add поставщик
```

List active keywords:

```
/keywords
```

### Add the first group

You need the **numeric chat ID** of the Telegram group. The easiest way to get it: add the bot to the group temporarily, or use a tool like [@userinfobot](https://t.me/userinfobot) forwarded from the group.

```
/addgroup -1001234567890
```

The Telegram user account (from step 2) must already be a member of this group.

Verify:

```
/listgroups
```

### Optional: adjust thresholds

```
/setthreshold relevance 0.6    # min relevance score (default 0.5)
/setlimit -1001234567890 10    # daily publish limit per group (default 5)
/setthreshold interval 15      # minutes between publishes (default 10)
```

All available threshold keys: `relevance`, `daily_limit`, `interval`, `quiet_start`, `quiet_end`, `delay_min`, `delay_max`.

## RAG (Knowledge Base)

RAG enriches draft generation with domain-specific context — marketplace guidelines, product specs, seller policies, etc. When enabled, relevant document fragments are injected into the LLM prompt alongside the message and thread context.

### Current status

The RAG retriever interface exists but the pgvector-based implementation is a stub (returns empty results). The infrastructure is wired end-to-end: the pipeline queries RAG after relevance scoring, and the prompt template includes a "Релевантные материалы" section.

### Preparing RAG documents

Place source documents in `docs/for-rag/` as Markdown files. Two reference files are already there:

```
docs/for-rag/
├── wb-guidelines.md        # Wildberries seller guidelines
└── ozon-content-guidelines.md   # Ozon content guidelines
```

### Enabling RAG for a group

Once the retriever is implemented, enable RAG per group:

```
/rag on -1001234567890
```

Or globally:

```
/rag on
```

Disable with `/rag off` or `/rag off <group_id>`.

### Implementing the retriever

To complete the RAG pipeline:

1. Create an Alembic migration adding a `knowledge_documents` table with a pgvector embedding column
2. Build a loader script that chunks the Markdown files, generates embeddings, and inserts them
3. Implement `PgVectorRAGRetriever.search()` in `src/mie/processing/rag.py` with a vector similarity query

## Channel Analysis

Analyze a group's message history to evaluate its quality and relevance:

```
/analyze -1001234567890
```

This triggers a backfill download (up to 10,000 messages, last 30 days), batch classification, and scoring. The owner receives a report in Russian with metrics: target ratio, questions/day, engagement score, noise ratio, and a recommendation.

## Bot Command Reference

| Command | Description |
|---------|-------------|
| `/addgroup <chat_id>` | Add a Telegram group for monitoring |
| `/removegroup <chat_id>` | Deactivate a group |
| `/listgroups` | List all active groups |
| `/keywords` | List active keywords |
| `/keywords add <word>` | Add a keyword |
| `/keywords remove <word>` | Remove a keyword |
| `/blacklist add <user_id> [reason]` | Blacklist a user (anti-spam) |
| `/blacklist remove <user_id>` | Remove from blacklist |
| `/setthreshold <key> <value>` | Set a global config threshold |
| `/setlimit <group_id> <N>` | Set daily publish limit for a group |
| `/rag on\|off [group_id]` | Enable/disable RAG |
| `/autoanalyze on\|off` | Auto-analyze newly added groups |
| `/queue` | Show publish queue status |
| `/queue flush` | Publish all queued drafts now |
| `/queue clear` | Discard all queued drafts |
| `/status` | Show daily statistics |
| `/analyze <group_id>` | Run channel analysis |

## Approval Workflow

When a message passes all filters and LLM scoring, the owner receives a notification with three buttons:

- **Publish** — queues the draft for publishing (subject to rate limits)
- **Edit** — enter a 30-minute editing window; send the corrected text as a reply
- **Ignore** — discard the draft

Rate limiting applies to all publishes: quiet hours (23:00–07:00 Moscow time), per-group daily limit, and a global interval between publishes. A random delay (30–120s) is added before each publish for natural timing.

## Development

```bash
uv sync                # install all dependencies (including dev)
ruff check src/        # lint
ruff format src/       # format
mypy src/              # type check (strict mode)
pytest tests/unit/     # unit tests
pytest tests/integration/  # integration tests (requires Docker for PostgreSQL)
```

Run a single test file or match by name:

```bash
pytest tests/unit/test_filters.py
pytest -k "test_keyword"
```

Integration tests use [testcontainers](https://testcontainers-python.readthedocs.io/) to spin up a PostgreSQL instance automatically.

## Production Notes

- Set `LOG_JSON=true` (default) for structured JSON logging via structlog
- For AWS RDS, set `DB_SSL_CA=/app/certs/rds-ca.pem` and place the CA bundle in `app/certs/`
- The Telethon session file is stored in a Docker volume (`session_data`) — back it up
- If the session gets invalidated, re-run `scripts/auth_telegram.py` and restart the listener
- Monitor `/health` endpoint for service status (checks DB, Redis, listener heartbeat, Celery worker)
- Monitor `/metrics` endpoint for operational stats (active groups, pending drafts, publish counts)
