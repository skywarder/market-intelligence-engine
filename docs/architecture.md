# Architecture Document

## Project: Market Intelligence Engine

| Field | Value |
|---|---|
| Version | 1.0 |
| Based on | SRS v2.0 |
| Date | 2026-03-04 |

---

## Table of Contents

1. [Design Principles](#1-design-principles)
2. [System Context](#2-system-context)
3. [Container Architecture](#3-container-architecture)
4. [Project Structure](#4-project-structure)
5. [Component Design](#5-component-design)
6. [Data Flow Pipelines](#6-data-flow-pipelines)
7. [Database Design](#7-database-design)
8. [Integration Patterns](#8-integration-patterns)
9. [Configuration Management](#9-configuration-management)
10. [Error Handling & Resilience](#10-error-handling--resilience)
11. [Deployment Architecture](#11-deployment-architecture)
12. [Architecture Decision Records](#12-architecture-decision-records)
13. [Development Guidelines](#13-development-guidelines)

---

## 1. Design Principles

| # | Principle | Rationale |
|---|---|---|
| 1 | **Human-in-the-loop** | Nothing is published without explicit owner approval (hard constraint) |
| 2 | **Async-first** | All I/O-bound operations (Telegram, LLM, DB) are async; Celery handles background work |
| 3 | **Fail-safe over fail-fast** | On error — queue, retry, notify; never silently drop messages |
| 4 | **Single responsibility per module** | Each Python module owns one concern — keeps the codebase testable and replaceable |
| 5 | **Configuration over code** | Thresholds, prompts, keywords — all stored in DB or env vars, changeable at runtime |
| 6 | **Anti-ban by design** | Rate limiting, random delays, and quiet hours are core — not afterthoughts |
| 7 | **Cost-aware LLM usage** | Cheap classifier first, expensive model only for confirmed targets |

---

## 2. System Context

```
                        ┌─────────────────────────┐
                        │      Owner (Human)       │
                        │  Reviews & approves via   │
                        │     Telegram Bot chat     │
                        └───────────┬─────────────┘
                                    │ Bot API
                                    ▼
┌──────────────┐   MTProto    ┌─────────────────────────────────────┐
│   Telegram   │◄────────────►│                                     │
│   Groups     │              │   Market Intelligence Engine        │
│  (50+ chats) │              │                                     │
└──────────────┘              │   ┌───────────┐  ┌──────────────┐  │
                              │   │ Listener   │  │ Approval Bot │  │
                              │   │ (Telethon) │  │ (aiogram)    │  │
                              │   └───────────┘  └──────────────┘  │
                              │   ┌───────────┐  ┌──────────────┐  │
                              │   │ Processor  │  │ Publisher    │  │
                              │   │ Pipeline   │  │ Module       │  │
                              │   └───────────┘  └──────────────┘  │
                              └──────────┬──────────────┬──────────┘
                                         │              │
                              ┌──────────▼──┐   ┌──────▼───────┐
                              │ PostgreSQL   │   │ Amazon       │
                              │ + pgvector   │   │ Bedrock      │
                              └─────────────┘   │ (Claude)     │
                                                └──────────────┘
```

**External dependencies:**

| System | Protocol | Purpose |
|---|---|---|
| Telegram (user account) | MTProto via Telethon | Listen to groups, publish answers |
| Telegram (bot) | Bot API via aiogram | Owner notifications, approval, admin commands |
| Amazon Bedrock | HTTPS via boto3 | LLM inference (relevance + draft generation) |
| PostgreSQL | TCP | Persistent storage |
| Redis | TCP | Celery broker, caching |

---

## 3. Container Architecture

The system runs as a set of long-running processes orchestrated by Docker Compose.

```
docker-compose.yml
├── listener          # Telethon event loop — message ingestion
├── bot               # aiogram event loop — approval flow & admin commands
├── worker            # Celery worker — processing pipeline, LLM calls, backfill
├── beat              # Celery beat — periodic tasks (re-analysis, health checks)
├── api               # FastAPI — health checks, optional REST endpoints
├── postgres           # PostgreSQL 15 + pgvector
└── redis             # Redis 7 — broker + cache
```

### Container Responsibilities

| Container | Process | Concurrency | Notes |
|---|---|---|---|
| `listener` | `python -m mie.listener` | Single process, async event loop | Must be single-instance (one Telegram session) |
| `bot` | `python -m mie.bot` | Single process, async event loop | Handles all bot interactions |
| `worker` | `celery -A mie.tasks worker -P solo` | Solo pool, `asyncio.run()` per task | Handles LLM calls, classification, analysis |
| `beat` | `celery -A mie.tasks beat` | Single process | Scheduler for periodic tasks |
| `api` | `uvicorn mie.api:app` | Single process, async | Lightweight health/metrics endpoint |
| `postgres` | PostgreSQL server | Connection pool (20 max) | Persistent volume |
| `redis` | Redis server | Single-threaded | Persistent AOF for task durability |

### Inter-Container Communication

```
listener ──(Celery task)──► worker
                               │
                               ├──(DB read/write)──► postgres
                               ├──(boto3 call)──► Bedrock
                               └──(Bot API call)──► Telegram Bot API ──► owner chat
                                                      │
bot ◄─── owner taps Publish/Edit/Ignore ──────────────┘
  │
  ├──(DB write: status=queued)──► postgres
  └──(Redis publish: mie:publish)──► listener ──(Telethon)──► Telegram Group
```

> **Key constraint:** A Telegram user session (Telethon) cannot be shared across processes. The `listener` container owns the sole Telethon client and is responsible for **all** Telegram user-account I/O: message ingestion, publishing answers, and downloading history for backfill analysis. Other containers communicate with the listener exclusively via Redis pub/sub channels.

---

## 4. Project Structure

```
market-intelligence-engine/
├── docker-compose.yml
├── Dockerfile
├── pyproject.toml              # Dependencies, project metadata (uv/poetry)
├── alembic/                    # Database migrations
│   ├── alembic.ini
│   ├── env.py
│   └── versions/
├── docs/
│   ├── SRS-v1.md
│   └── architecture.md
├── tests/
│   ├── conftest.py
│   ├── unit/
│   │   ├── test_filters.py
│   │   ├── test_relevance.py
│   │   ├── test_context_builder.py
│   │   ├── test_rate_limiter.py
│   │   └── test_channel_analyzer.py
│   └── integration/
│       ├── test_pipeline.py
│       └── test_approval_flow.py
├── src/
│   └── mie/                    # Main package: Market Intelligence Engine
│       ├── __init__.py
│       ├── settings.py         # Pydantic Settings — env vars, defaults
│       │
│       ├── db/                 # Database layer
│       │   ├── __init__.py
│       │   ├── engine.py       # SQLAlchemy async engine & session factory
│       │   ├── models.py       # ORM models (Groups, Messages, Drafts, etc.)
│       │   └── repositories/   # Data access layer
│       │       ├── __init__.py
│       │       ├── groups.py
│       │       ├── messages.py
│       │       ├── drafts.py
│       │       ├── keywords.py
│       │       ├── blacklist.py
│       │       ├── config.py
│       │       └── channel_stats.py
│       │
│       ├── listener/           # Telegram Listener (Telethon)
│       │   ├── __init__.py
│       │   ├── client.py       # Telethon client init, session management
│       │   ├── handlers.py     # Event handlers for new messages
│       │   └── __main__.py     # Entry point: python -m mie.listener
│       │
│       ├── processing/         # Message Processing Pipeline
│       │   ├── __init__.py
│       │   ├── filters.py      # Keyword filter, anti-spam rules
│       │   ├── relevance.py    # LLM-based relevance scoring
│       │   ├── context.py      # Thread context assembly
│       │   ├── rag.py          # RAG retrieval (pgvector queries)
│       │   └── pipeline.py     # Orchestrator: filter → score → context → generate
│       │
│       ├── llm/                # LLM Integration
│       │   ├── __init__.py
│       │   ├── bedrock.py      # Bedrock client wrapper (boto3)
│       │   ├── prompts.py      # Prompt templates (system + user)
│       │   └── schemas.py      # Pydantic models for LLM input/output
│       │
│       ├── bot/                # Approval Bot (aiogram)
│       │   ├── __init__.py
│       │   ├── app.py          # Bot initialization, dispatcher setup
│       │   ├── handlers/
│       │   │   ├── __init__.py
│       │   │   ├── approval.py     # Publish / Edit / Ignore callbacks
│       │   │   ├── groups.py       # /addgroup, /removegroup, /listgroups
│       │   │   ├── keywords.py     # /keywords add/remove
│       │   │   ├── config.py       # /setlimit, /setthreshold, /rag, etc.
│       │   │   ├── queue.py        # /queue, /queue flush, /queue clear
│       │   │   ├── analysis.py     # /analyze, /autoanalyze
│       │   │   └── status.py       # /status
│       │   ├── keyboards.py    # Inline keyboards for approval flow
│       │   ├── middleware.py    # Auth middleware (owner ID check)
│       │   └── __main__.py     # Entry point: python -m mie.bot
│       │
│       ├── publisher/          # Publishing Module
│       │   ├── __init__.py
│       │   ├── rate_limiter.py # Per-group limits, global interval, quiet hours
│       │   ├── queue.py        # Publication queue management
│       │   └── sender.py       # Telethon send logic + delay
│       │
│       ├── analyzer/           # Channel Quality Analysis
│       │   ├── __init__.py
│       │   ├── backfill.py     # History download (iter_messages)
│       │   ├── classifier.py   # Batch message classification
│       │   ├── metrics.py      # Channel score computation
│       │   └── report.py       # Report formatting for bot
│       │
│       ├── tasks/              # Celery Tasks
│       │   ├── __init__.py     # Celery app instance
│       │   ├── processing.py   # process_message task
│       │   ├── publishing.py   # publish_draft task
│       │   ├── analysis.py     # analyze_channel task
│       │   └── periodic.py     # Beat schedule (weekly re-analysis, health)
│       │
│       └── api/                # FastAPI (health/metrics)
│           ├── __init__.py
│           ├── app.py          # FastAPI app
│           ├── routes.py       # /health, /metrics
│           └── __main__.py     # Entry point: python -m mie.api
```

### Package Dependency Rules

To keep the architecture clean, modules follow strict dependency direction:

```
settings ◄── everything (global config)
db       ◄── processing, publisher, analyzer, bot, tasks
llm      ◄── processing, analyzer
listener ──► tasks (dispatches Celery tasks only)
bot      ──► tasks (dispatches publish tasks)
tasks    ──► processing, publisher, analyzer (orchestration)
```

**Forbidden:** `listener` must never import from `bot`; `bot` must never import from `listener`. They communicate exclusively via DB + Celery tasks.

---

## 5. Component Design

### 5.1 Telegram Listener

**Responsibility:** Maintain a persistent connection to Telegram, receive messages from monitored groups, persist them to DB, and dispatch processing tasks.

```python
# Simplified flow in handlers.py
@client.on(events.NewMessage)
async def on_new_message(event):
    # 1. Check if chat is in active groups (cached set, refreshed periodically)
    if event.chat_id not in active_groups:
        return

    # 2. Skip non-text messages (media without caption, stickers, voice)
    if not extract_text(event.message):
        return

    # 3. Persist raw message to DB
    msg = await message_repo.create(map_event_to_model(event))

    # 4. Dispatch async processing
    process_message.delay(msg.id)
```

**Design decisions:**
- Active groups set is cached in memory, refreshed every 60s from DB.
- Telethon client runs in a single asyncio event loop.
- The listener does NOT perform any filtering or LLM calls — it only ingests and dispatches.
- Session file is stored as a Docker volume, encrypted at rest.

### 5.2 Message Processing Pipeline

**Responsibility:** Take a raw message ID, apply filters, score relevance, build context, generate a draft, and notify the owner.

```
process_message(message_id)
    │
    ▼
┌──────────────┐    skip     ┌─────────┐
│ Keyword      ├────────────►│ Mark as │
│ Filter       │  no match   │filtered │
└──────┬───────┘             └─────────┘
       │ match
       ▼
┌──────────────┐    skip     ┌─────────┐
│ Anti-Spam    ├────────────►│ Mark as │
│ Rules        │  blocked    │filtered │
└──────┬───────┘             └─────────┘
       │ pass
       ▼
┌──────────────┐
│ Thread       │  Fetch up to 5 parent messages (DB query, cheap)
│ Context      │
└──────┬───────┘
       │ thread messages
       ▼
┌──────────────┐    skip     ┌─────────┐
│ Relevance    ├────────────►│ Mark as │
│ Scorer (LLM) │  score<thr  │filtered │
│ (msg+thread) │  !question  │         │
└──────┬───────┘             └─────────┘
       │ relevant
       ▼
┌──────────────┐
│ Full Context │  Add group metadata + optional RAG documents
│ Builder      │
└──────┬───────┘
       │ full context assembled
       ▼
┌──────────────┐
│ Draft        │
│ Generator    │
│ (LLM)        │
└──────┬───────┘
       │ draft ready
       ▼
┌──────────────┐
│ Save Draft   │
│ + Notify Bot │
└──────────────┘
```

> **Pipeline ordering rationale:** Thread context retrieval (a DB query for up to 5 messages) is placed *before* relevance scoring because FR-7 requires "message text + thread context" as classifier input. The heavier context operations (RAG vector search) remain *after* scoring to avoid unnecessary cost on irrelevant messages.

**Implementation:** `pipeline.py` orchestrates this as a sequential chain within a single Celery task. Each step is a function call — no sub-tasks, keeping the flow traceable.

```python
# processing/pipeline.py
async def process_message(message_id: int) -> None:
    msg = await message_repo.get(message_id)

    # Step 1: cheap in-memory filter (no I/O)
    if not keyword_filter.matches(msg.text):
        await message_repo.update_status(msg.id, "filtered")
        return

    # Step 2: cheap DB checks (anti-spam rules)
    if await antispam.is_blocked(msg):
        await message_repo.update_status(msg.id, "filtered")
        return

    # Step 3: fetch thread context (DB query, needed for relevance scoring per FR-7)
    thread_messages = await message_repo.get_thread(
        msg.group_id, msg.reply_to_message_id, limit=5
    )

    # Step 4: LLM relevance classification (Haiku — cheap, ~0.5s)
    relevance = await relevance_scorer.score(msg.text, thread_messages)
    await message_repo.update_relevance(msg.id, relevance)

    if not relevance.is_relevant:
        await message_repo.update_status(msg.id, "filtered")
        return

    # Step 5: build full context (group metadata + optional RAG)
    context = await context_builder.build(msg, thread_messages)

    # Step 6: LLM draft generation (Sonnet — expensive, ~3-5s)
    draft = await draft_generator.generate(msg, context)
    await draft_repo.create(draft)
    await message_repo.update_status(msg.id, "draft")

    # Step 7: notify owner via Bot API
    await notify_owner(draft.id)
```

> **Celery bridge:** This async function is called from a Celery task via `asyncio.run()`. The worker uses the `solo` pool (single-threaded), so each task gets its own event loop. See ADR-6.

### 5.3 Relevance Scorer

**Responsibility:** Classify a message via lightweight LLM call.

- Uses a cheaper/faster model call (Bedrock Haiku or a short Sonnet prompt).
- Returns structured output: `relevance_score`, `category`, `is_question`.
- Prompt is stored in DB (`config` table), changeable at runtime.

**Schema:**

```python
class RelevanceResult(BaseModel):
    relevance_score: float  # 0.0–1.0
    category: Literal[
        "conversion", "advertising", "product_card",
        "logistics", "penalties", "pricing", "other"
    ]
    is_question: bool
```

### 5.4 Context Builder

**Responsibility:** Assemble the full context needed for draft generation. Thread retrieval happens earlier in the pipeline (before relevance scoring); the context builder adds group metadata and optional RAG.

Steps:
1. Accept pre-fetched thread messages (already retrieved in pipeline step 3).
2. Fetch group metadata (title, category).
3. If RAG is enabled for this group, query pgvector for top-5 relevant documents.
4. Format everything into a structured context block.

```python
@dataclass
class MessageContext:
    target_message: str
    thread_messages: list[str]      # up to 5 preceding (pre-fetched)
    group_title: str
    group_category: str | None
    rag_documents: list[str] | None # top-5 if RAG enabled
```

### 5.5 Draft Generator

**Responsibility:** Call Bedrock Claude Sonnet to produce an expert answer.

- System prompt is loaded from DB (`config` table, key `system_prompt`).
- User prompt is built from a Jinja2 template with `MessageContext` fields.
- Response is parsed into structured output: `draft_answer`, `confidence_score`, `risk_flag`.
- Retries on transient Bedrock errors (3 attempts, exponential backoff).

### 5.6 Approval Bot

**Responsibility:** Present drafts to the owner, handle approval actions, manage admin commands.

**Architecture (aiogram 3.x):**

```
bot/
├── app.py           # Bot + Dispatcher + Router setup
├── middleware.py     # OwnerAuthMiddleware — checks user_id == OWNER_ID
├── keyboards.py     # InlineKeyboardMarkup factories
└── handlers/
    ├── approval.py  # CallbackQuery handlers for Publish/Edit/Ignore
    ├── groups.py    # Command handlers for group management
    └── ...          # One module per command group
```

**Approval flow state machine:**

```
                    ┌─────────┐
         ┌─────────│ pending  │─────────┐
         │         └─────────┘         │
    [Publish]      [Edit]          [Ignore]
         │            │                │
         ▼            ▼                ▼
    ┌─────────┐  ┌──────────┐    ┌─────────┐
    │ queued   │  │ editing  │    │ ignored │
    └────┬────┘  └─────┬────┘    └─────────┘
         │             │
         │        [text received]
         │             │
         │             ▼
         │        ┌──────────┐
         │        │ queued   │
         │        └────┬─────┘
         ▼             ▼
    ┌──────────────────────┐
    │   Rate Limiter       │
    │   (delay + checks)   │
    └──────────┬───────────┘
               ▼
          ┌──────────┐
          │published │
          └──────────┘
```

**Edit timeout:** When the owner taps Edit, a Celery task is scheduled with a 30-minute ETA. If no corrected text is received by then, the task reverts the draft to `pending` and notifies the owner.

### 5.7 Publisher

**Responsibility:** Deliver approved answers to Telegram groups, enforcing all rate limits.

**Rate Limiter** (`rate_limiter.py`):

```python
class RateLimiter:
    async def can_publish(self, group_id: int) -> tuple[bool, datetime | None]:
        """
        Returns (allowed, earliest_allowed_time).
        Checks:
        1. Quiet hours (23:00–07:00) → queue until 07:00
        2. Per-group daily limit (default 5)
        3. Global 10-min interval between any two publications
        """
```

**Publication queue** (`queue.py`):
- Drafts that pass approval but can't publish immediately are stored with status `queued` in DB.
- The listener runs a periodic asyncio task (every 60s) that queries for `queued` drafts, re-checks rate limits, and publishes eligible ones. This runs alongside the Redis pub/sub subscriber for immediate publish signals.

**Sender** (`sender.py`):
- Applies random delay (30–120s) before sending.
- Calls Telethon `send_message()` as a reply to the original message.
- Handles `FloodWaitError`, `ChatWriteForbiddenError`, and bans — notifies the owner on any failure.

### 5.8 Channel Analyzer

**Responsibility:** Download group history, classify messages in batches, compute quality metrics, and generate a report.

```
analyze_channel(group_id)        [Worker — Celery task]
    │
    ▼
  Request history download        publish to Redis mie:backfill
    │
    ▼
┌──────────────────┐              [Listener — picks up from Redis]
│ Download history  │  iter_messages(limit=10000, offset_date=30d ago)
│ (backfill.py)     │  Handles FloodWaitError with sleep
│                   │  Stores raw messages to DB
└────────┬─────────┘
         │ publishes completion to Redis mie:backfill_done
         ▼
┌──────────────────┐              [Worker — resumes]
│ Classify batches  │  Reads stored messages from DB
│ (classifier.py)   │  50–100 messages per LLM call, cheap model
└────────┬─────────┘
         │ classified[]
         ▼
┌──────────────────┐
│ Compute metrics   │  Weighted score formula
│ (metrics.py)      │
└────────┬─────────┘
         │ ChannelScore
         ▼
┌──────────────────┐
│ Save + Report     │  Persist to channel_stats, send report via Bot API
│ (report.py)       │
└──────────────────┘
```

**Cross-container split:** The download step requires Telethon (listener's responsibility). The worker publishes a download request to Redis `mie:backfill`. The listener picks it up, downloads messages to the `messages` table (with a special `backfill` status or a flag), and publishes completion to `mie:backfill_done`. The worker then reads the stored messages from DB for classification — no Telethon access needed.

**Cost optimization:** Messages shorter than 150 characters or clearly not questions (heuristic: no `?` and no question words) skip LLM classification entirely.

**Concurrency:** The download runs in the listener's event loop but does NOT block message ingestion (both are async tasks in the same loop). Classification runs on the worker. Neither blocks the bot.

---

## 6. Data Flow Pipelines

### 6.1 Real-Time Message Processing

```
[Telegram Group] ──(MTProto)──► [Listener Container]
                                      │
                                  save to DB (messages table, status='new')
                                      │
                                  dispatch Celery task: process_message
                                      │
                                      ▼
                               [Worker Container]
                                      │
                            ┌─── keyword_filter ───┐
                            │                      │ no match → status='filtered'
                            │ match                │
                            ▼                      │
                        antispam_check ────────────┤ blocked → status='filtered'
                            │ pass                 │
                            ▼                      │
                      thread_context (DB) ─────────┤
                            │ thread messages      │
                            ▼                      │
                    relevance_score (LLM) ─────────┤ low score → status='filtered'
                            │ relevant             │
                            ▼                      │
                  full_context (meta + RAG)         │
                            │                      │
                            ▼                      │
                    draft_generator (LLM)          │
                            │                      │
                            ▼                      │
                     save draft to DB              │
                     status='draft'                │
                            │                      │
                    notify_owner (Bot API call)     │
                            │                      │
                            ▼                      │
                     [Bot Container]               │
                     send inline message           │
                     to owner                      │
                                                   │
                     [Owner decides]               │
                            │                      │
                ┌───────────┼───────────┐          │
                ▼           ▼           ▼          │
           [Publish]   [Edit]      [Ignore]        │
                │           │           │          │
                ▼           ▼           ▼          │
          rate_limiter  wait_text   status=        │
                │        30min     'ignored'       │
                ▼           │                      │
          random_delay      ▼                      │
          30–120s     rate_limiter                  │
                │           │                      │
                ▼           ▼                      │
          [Listener Container]                     │
          Telethon send_message                    │
          as reply                                 │
                │                                  │
                ▼                                  │
          status='published'                       │
          log all data                             │
```

### 6.2 Channel Analysis (Backfill)

```
[Admin: /analyze <group>] or [Auto on group add]
         │
         ▼
  Celery task: analyze_channel(group_id)     [Worker]
         │
    Publish download request to Redis mie:backfill
         │
         ▼
  [Listener Container]
         │
    Download up to 10,000 messages (30 days)
    via Telethon iter_messages
    Store to DB (messages table)
         │
    Publish completion to Redis mie:backfill_done
         │
         ▼
  [Worker Container resumes]
         │
    Read stored messages from DB
    Batch classify (50–100 per batch) via cheap LLM
         │
    Compute weighted metrics
         │
    Persist to channel_stats
         │
    Send report to owner via Bot API
```

---

## 7. Database Design

### 7.1 Schema Additions (beyond SRS)

The SRS defines the core schema. The architecture adds the following columns to support the approval state machine and bot notification tracking:

**`drafts` table — added columns:**

| Column | Type | Description |
|---|---|---|
| `status` | VARCHAR(20) DEFAULT 'pending' | State machine: `pending` / `queued` / `editing` / `published` / `ignored` |
| `bot_message_id` | BIGINT | Telegram message ID of the notification sent to the owner (needed to update the message after action) |

> **Why `status` in addition to `approval_action`:** `approval_action` records the owner's decision (publish/edit/ignore). `status` tracks the lifecycle state, which includes intermediate states like `queued` (approved but rate-limited) and `editing` (waiting for corrected text). These are not the same: a draft can have `approval_action = 'publish'` while `status = 'queued'`.

### 7.2 ORM Layer

We use **SQLAlchemy 2.0** with async support (`asyncpg` driver).

```python
# db/models.py — all models inherit from a common Base
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

class Base(DeclarativeBase):
    pass

class Group(Base):
    __tablename__ = "groups"
    id: Mapped[int] = mapped_column(primary_key=True)
    telegram_chat_id: Mapped[int] = mapped_column(BigInteger, unique=True)
    # ... (per SRS schema)

class Message(Base):
    __tablename__ = "messages"
    # ... (per SRS schema)
    __table_args__ = (
        Index("ix_messages_group_status", "group_id", "status"),
        Index("ix_messages_group_created", "group_id", "created_at"),
        UniqueConstraint("telegram_message_id", "group_id"),
    )
```

### 7.3 Repository Pattern

Each table has a repository class in `db/repositories/` providing typed async methods:

```python
class MessageRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def create(self, data: MessageCreate) -> Message: ...
    async def get(self, message_id: int) -> Message | None: ...
    async def update_status(self, message_id: int, status: str) -> None: ...
    async def get_thread(self, group_id: int, reply_to_id: int, limit: int = 5) -> list[Message]: ...
```

This keeps SQL queries centralized and testable.

### 7.4 Migrations

Alembic with async support. Each schema change produces a migration file in `alembic/versions/`.

### 7.5 pgvector Extension

For the optional RAG feature:

```sql
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE knowledge_documents (
    id SERIAL PRIMARY KEY,
    content TEXT NOT NULL,
    embedding vector(1536),  -- dimension depends on embedding model
    metadata JSONB,
    created_at TIMESTAMPTZ DEFAULT now()
);

CREATE INDEX ON knowledge_documents USING ivfflat (embedding vector_cosine_ops);
```

This table is not in the SRS schema because RAG is optional, but the architecture supports it.

---

## 8. Integration Patterns

### 8.1 Telegram (Telethon — User Account)

**Session management:**
- Session is stored as a `.session` file in a Docker volume.
- First run requires interactive auth (phone + code). After that, the session persists.
- On `AuthKeyUnregisteredError` — alert the owner via bot.

**Connection resilience:**
- Telethon has built-in reconnection.
- On `ConnectionError` — exponential backoff (1s, 2s, 4s, ..., max 60s).
- On account restriction — stop publishing, alert owner, keep listening if possible.

**Publishing via Telethon from Bot/Worker:**
- Neither the bot nor the worker can use Telethon directly (single session per account).
- The bot marks the draft as `queued` in the DB and publishes the draft ID to the `mie:publish` Redis channel.
- The listener subscribes to `mie:publish`, checks rate limits, applies the random delay, and sends via Telethon.
- If rate-limited at the moment of receiving the signal, the draft stays `queued` in DB. A periodic asyncio task in the listener (every 60s) drains the queue by re-checking rate limits for all `queued` drafts.

### 8.2 Telegram (aiogram — Bot)

**Webhook vs polling:** Use long polling in MVP (simpler, no need for external URL).

**Bot API calls from Worker:** The worker needs to send draft notifications to the owner (step 7 of the pipeline). This is done via a standalone `aiogram.Bot` instance (not the Dispatcher — which runs in the bot container). The Bot API is stateless HTTP, so any process with the `BOT_TOKEN` can call `send_message()`. This avoids coupling the worker to the bot container.

**Auth middleware:**
```python
class OwnerAuthMiddleware(BaseMiddleware):
    async def __call__(self, handler, event, data):
        if event.from_user.id != settings.OWNER_TELEGRAM_ID:
            return  # silently ignore non-owner messages
        return await handler(event, data)
```

### 8.3 Amazon Bedrock (LLM)

**Client wrapper** (`llm/bedrock.py`):

```python
class BedrockLLM:
    def __init__(self):
        self.client = boto3.client("bedrock-runtime", region_name=settings.AWS_REGION)

    async def invoke(self, system: str, user: str, max_tokens: int = 2048) -> dict:
        # Uses asyncio.to_thread() to avoid blocking the event loop
        response = await asyncio.to_thread(
            self.client.invoke_model,
            modelId=settings.BEDROCK_MODEL_ID,
            body=json.dumps({
                "anthropic_version": "bedrock-2023-05-31",
                "system": system,
                "messages": [{"role": "user", "content": user}],
                "max_tokens": max_tokens,
            }),
        )
        return json.loads(response["body"].read())
```

**Two usage profiles:**

| Purpose | Model | Max tokens | Expected latency |
|---|---|---|---|
| Relevance scoring | Claude Haiku 4.5 | 256 | ~0.5s |
| Draft generation | Claude Sonnet 4.6 | 2048 | ~3–5s |

### 8.4 Communication Between Containers

| From | To | Mechanism |
|---|---|---|
| Listener → Worker | Celery task dispatch (Redis broker) |
| Worker → Owner | Direct Bot API call (`aiogram.Bot.send_message`) |
| Bot → Listener | Redis pub/sub channel `mie:publish` |
| Bot/Worker → Listener | Redis pub/sub channel `mie:backfill` (for history download) |
| Any → DB | SQLAlchemy async sessions via connection pool |

The listener subscribes to two Redis channels:
- `mie:publish` — bot publishes a draft ID when the owner approves. The listener checks rate limits, applies delay, and sends via Telethon.
- `mie:backfill` — worker requests a history download for channel analysis. The listener downloads via `iter_messages()`, stores to DB, and publishes completion to `mie:backfill_done`.

---

## 9. Configuration Management

### 9.1 Environment Variables (Secrets)

Managed via `.env` file (not committed) and Docker Compose `env_file`:

```
# Telegram
TELEGRAM_API_ID=...
TELEGRAM_API_HASH=...
TELEGRAM_SESSION_NAME=mie_session
BOT_TOKEN=...
OWNER_TELEGRAM_ID=...

# AWS
AWS_ACCESS_KEY_ID=...
AWS_SECRET_ACCESS_KEY=...
AWS_REGION=us-east-1
BEDROCK_MODEL_ID=us.anthropic.claude-sonnet-4-6-v1

# Database
DATABASE_URL=postgresql+asyncpg://mie:password@postgres:5432/mie

# Redis
REDIS_URL=redis://redis:6379/0
```

### 9.2 Application Settings (Pydantic)

```python
# settings.py
from pydantic_settings import BaseSettings

class Settings(BaseSettings):
    # Telegram
    telegram_api_id: int
    telegram_api_hash: str
    telegram_session_name: str = "mie_session"
    bot_token: str
    owner_telegram_id: int

    # AWS
    aws_region: str = "us-east-1"
    bedrock_model_id: str = "us.anthropic.claude-sonnet-4-6-v1"
    bedrock_classifier_model_id: str = "us.anthropic.claude-haiku-4-5-20251001"

    # Database
    database_url: str

    # Redis
    redis_url: str = "redis://redis:6379/0"

    # Defaults (overridable via DB config table)
    default_relevance_threshold: float = 0.5
    default_daily_publish_limit: int = 5
    default_min_publish_interval_minutes: int = 10
    default_quiet_hours_start: int = 23
    default_quiet_hours_end: int = 7
    default_publish_delay_min: int = 30
    default_publish_delay_max: int = 120

    class Config:
        env_file = ".env"
```

### 9.3 Runtime Configuration (DB)

The `config` table stores JSON-encoded values for parameters that must be changeable via admin bot commands without restart:

| Key | Example Value | Changed via |
|---|---|---|
| `relevance_threshold` | `0.5` | `/setthreshold relevance 0.6` |
| `max_thread_replies` | `10` | `/setthreshold max_replies 15` |
| `max_message_age_hours` | `2` | `/setthreshold max_age 4` |
| `min_message_length` | `20` | `/setthreshold min_length 30` |
| `quiet_hours_start` | `23` | `/setthreshold quiet_start 22` |
| `quiet_hours_end` | `7` | `/setthreshold quiet_end 8` |
| `system_prompt` | `"You are an expert..."` | `/setprompt` (multi-line input) |
| `auto_analyze_on_add` | `true` | `/autoanalyze on/off` |

| `timezone` | `"Europe/Moscow"` | `/setthreshold timezone Europe/Moscow` |

Runtime config is cached in memory with a 60-second TTL to avoid DB hits on every message.

> **Timezone:** Quiet hours (FR-21) are defined in "server time" per SRS. Since the server may run in UTC (e.g., AWS), the `timezone` config parameter controls the local time zone used for quiet hours evaluation. Default: `Europe/Moscow`.

---

## 10. Error Handling & Resilience

### 10.1 Retry Strategy

| Operation | Retries | Backoff | On exhaustion |
|---|---|---|---|
| Bedrock LLM call | 3 | Exponential (1s, 2s, 4s) | Log error, skip message, alert owner |
| Telethon publish | 2 | Linear (30s) | Queue for later, alert owner |
| DB write | 3 | Exponential (0.5s, 1s, 2s) | Celery task retry |
| Telegram history download | Automatic | FloodWaitError sleep | Partial results accepted |

### 10.2 Circuit Breaker Pattern

For the Bedrock LLM integration:
- If 5 consecutive calls fail within 2 minutes → open circuit (stop calling).
- Alert the owner via bot: "LLM service unavailable."
- After 5 minutes → half-open (try one call).
- On success → close circuit, resume normal operation.

### 10.3 Dead Letter Queue

Celery tasks that fail after all retries are moved to a dead letter queue (`mie_dlq` in Redis). A daily Celery beat task reports DLQ size to the owner.

### 10.4 Health Checks

FastAPI `/health` endpoint checks:
- DB connection (SELECT 1).
- Redis connection (PING).
- Telethon session status (via shared Redis flag).
- Celery worker status (inspect ping).

Docker Compose `healthcheck` uses this endpoint for container orchestration.

---

## 11. Deployment Architecture

### 11.1 Infrastructure (MVP)

Single server deployment:

```
┌──────────────────────────────────────────────┐
│                 VPS / EC2                      │
│                                               │
│   ┌─────────────────────────────────────┐    │
│   │         Docker Compose               │    │
│   │                                      │    │
│   │  ┌──────────┐  ┌──────────┐         │    │
│   │  │ listener │  │   bot    │         │    │
│   │  └──────────┘  └──────────┘         │    │
│   │  ┌──────────┐  ┌──────────┐         │    │
│   │  │  worker  │  │   beat   │         │    │
│   │  └──────────┘  └──────────┘         │    │
│   │  ┌──────────┐                        │    │
│   │  │   api    │                        │    │
│   │  └──────────┘                        │    │
│   │  ┌──────────┐  ┌──────────┐         │    │
│   │  │ postgres │  │  redis   │         │    │
│   │  └──────────┘  └──────────┘         │    │
│   │                                      │    │
│   │  Volumes:                            │    │
│   │    - pg_data (PostgreSQL)            │    │
│   │    - redis_data (AOF persistence)    │    │
│   │    - session_data (Telethon .session) │    │
│   └─────────────────────────────────────┘    │
│                                               │
└──────────────────────────────────────────────┘
```

**Minimum server requirements (MVP):**

| Resource | Requirement |
|---|---|
| CPU | 2 vCPU |
| RAM | 4 GB |
| Disk | 40 GB SSD |
| OS | Ubuntu 22.04 LTS |
| Network | Static IP, outbound HTTPS |

### 11.2 Docker Compose Structure

```yaml
# docker-compose.yml (simplified)
services:
  postgres:
    image: pgvector/pgvector:pg15
    volumes:
      - pg_data:/var/lib/postgresql/data
    environment:
      POSTGRES_DB: mie
      POSTGRES_USER: mie
      POSTGRES_PASSWORD: ${POSTGRES_PASSWORD}
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U mie"]

  redis:
    image: redis:7-alpine
    command: redis-server --appendonly yes
    volumes:
      - redis_data:/data
    healthcheck:
      test: ["CMD", "redis-cli", "ping"]

  listener:
    build: .
    command: python -m mie.listener
    env_file: .env
    volumes:
      - session_data:/app/sessions
    depends_on:
      postgres: { condition: service_healthy }
      redis: { condition: service_healthy }
    restart: always

  bot:
    build: .
    command: python -m mie.bot
    env_file: .env
    depends_on:
      postgres: { condition: service_healthy }
      redis: { condition: service_healthy }
    restart: always

  worker:
    build: .
    command: celery -A mie.tasks worker -l info -P solo
    env_file: .env
    depends_on:
      postgres: { condition: service_healthy }
      redis: { condition: service_healthy }
    restart: always

  beat:
    build: .
    command: celery -A mie.tasks beat -l info
    env_file: .env
    depends_on:
      redis: { condition: service_healthy }
    restart: always

  api:
    build: .
    command: uvicorn mie.api.app:app --host 0.0.0.0 --port 8000
    env_file: .env
    ports:
      - "8000:8000"
    depends_on:
      postgres: { condition: service_healthy }
      redis: { condition: service_healthy }

volumes:
  pg_data:
  redis_data:
  session_data:
```

### 11.3 Logging & Monitoring

| Concern | Solution |
|---|---|
| Application logs | `structlog` → JSON format → stdout (Docker captures) |
| Log aggregation | Docker logging driver → local file rotation (MVP) |
| Metrics | `/metrics` endpoint (processing counts, LLM latency, queue size) |
| Alerting | Owner notifications via bot (account issues, LLM down, DLQ non-empty) |

---

## 12. Architecture Decision Records

### ADR-1: Telethon Publishing via Listener Container

**Context:** The Celery worker needs to publish messages to Telegram via the user account, but a Telethon session can only be used by one process.

**Decision:** Publishing is done by the listener container, triggered via Redis pub/sub from the bot (on owner approval).

**Alternatives considered:**
- Sharing the Telethon session across processes — rejected (Telegram disconnects concurrent sessions).
- Running Telethon in the worker — rejected (would require two sessions or moving the listener to the worker, increasing coupling).

**Consequences:** Adds slight complexity (pub/sub coordination), but maintains clean separation and avoids Telegram session conflicts.

### ADR-2: aiogram for Bot (not python-telegram-bot)

**Context:** SRS lists both aiogram and python-telegram-bot as options.

**Decision:** Use aiogram 3.x.

**Rationale:**
- Native async/await (matches the rest of the stack).
- Built-in middleware, routers, and FSM for the edit flow.
- Better performance for a single long-running bot process.

### ADR-3: Repository Pattern over Raw SQLAlchemy Queries

**Context:** Need a data access strategy that keeps SQL centralized.

**Decision:** Each DB table gets a repository class with typed methods.

**Rationale:**
- Makes queries testable in isolation (mock the repository, not the session).
- Prevents SQL from leaking into business logic.
- Slight overhead is acceptable given the codebase size.

### ADR-4: Single Celery Task for Processing Pipeline

**Context:** The message processing pipeline has multiple steps (filter → score → context → generate). Could be a Celery chain or a single task.

**Decision:** Single task function with sequential function calls.

**Rationale:**
- Simpler debugging (one task ID, one traceback).
- No inter-task serialization overhead.
- Steps are fast and tightly coupled — no benefit from parallelism.
- If one step fails, the entire task retries from the beginning (acceptable for idempotent reads).

### ADR-5: Two LLM Models (Cost Optimization)

**Context:** Using Claude Sonnet for every message (including classification) is expensive at scale (10K+ messages/day).

**Decision:** Use Claude Haiku for relevance classification, Claude Sonnet for draft generation.

**Rationale:**
- Haiku is ~10x cheaper per token.
- Classification requires only a short response (score + category).
- Draft generation requires Sonnet's superior writing quality.
- Expected cost: ~90% of messages are filtered before reaching Sonnet.

### ADR-6: Celery Solo Pool with asyncio.run() Bridge

**Context:** The entire codebase is async (Telethon, aiogram, SQLAlchemy+asyncpg, asyncio.to_thread for boto3). Celery's default prefork pool runs synchronous Python and forks processes — `asyncpg` connections cannot survive a fork.

**Decision:** Use Celery with `-P solo` (single-threaded pool). Each task calls `asyncio.run(async_handler())`.

```python
@celery_app.task(bind=True, max_retries=3)
def process_message(self, message_id: int):
    asyncio.run(_process_message(message_id))
```

**Alternatives considered:**
- Celery with prefork pool — rejected (asyncpg fork incompatibility, requires sync DB driver).
- Celery with gevent pool — rejected (fragile monkey-patching, known conflicts with asyncpg/Telethon).
- Replace Celery with arq (async-native Redis queue) — viable but less mature; SRS specifies Celery.
- No task queue (process everything in the listener's event loop) — rejected (SRS NFR: backfill must not block listener; LLM outages would block ingestion).

**Consequences:**
- One task runs at a time per worker container. For MVP throughput (~1-2 messages/minute through the full pipeline), this is adequate.
- Async concurrency within a task is still available via `asyncio.gather()` (useful for batch classification during backfill).
- To scale later, run additional worker containers.

---

## 13. Development Guidelines

### 13.1 Dependency Management

Use `uv` with `pyproject.toml`. Lock file committed to repo.

### 13.2 Testing Strategy

| Level | Tool | Scope |
|---|---|---|
| Unit | pytest + pytest-asyncio | Filters, relevance logic, rate limiter, metrics |
| Integration | pytest + testcontainers | DB repositories, full pipeline with mock LLM |
| E2E | Manual | Telegram listener → approval → publish cycle |

**Mocking strategy:**
- LLM calls: mock `BedrockLLM.invoke()` to return fixture responses.
- Telegram: mock Telethon event objects; no live Telegram API in tests.
- DB: Use testcontainers-postgres for integration tests.

### 13.3 Code Quality

| Tool | Purpose |
|---|---|
| ruff | Linting + formatting |
| mypy | Static type checking |
| pre-commit | Enforce checks before commit |

### 13.4 Branching Strategy

- `main` — stable, deployable.
- `feature/*` — feature branches, merged via PR.
- `fix/*` — bug fix branches.

### 13.5 Recommended Development Order

| Phase | Modules | Dependencies |
|---|---|---|
| 1 | `settings`, `db/` (models, engine, repositories), migrations | None |
| 2 | `llm/` (bedrock client, prompts, schemas) | Phase 1 |
| 3 | `listener/` (Telethon client, handlers) | Phase 1 |
| 4 | `processing/` (filters, relevance, context, pipeline) | Phase 1, 2 |
| 5 | `bot/` (approval flow, admin commands) | Phase 1 |
| 6 | `publisher/` (rate limiter, queue, sender) | Phase 1, 3 |
| 7 | `analyzer/` (backfill, classifier, metrics, report) | Phase 1, 2 |
| 8 | `tasks/` (Celery integration), `api/` | All above |
| 9 | Docker Compose, deployment, E2E testing | All above |
