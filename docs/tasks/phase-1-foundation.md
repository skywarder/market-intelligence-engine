# Phase 1 — Foundation: Settings, Database, Repositories

**Dependencies:** None
**Estimated duration:** 2–3 days
**Modules:** `src/mie/settings.py`, `src/mie/db/`

---

## Task 1.1: Project Scaffolding

**File:** `pyproject.toml`, `Dockerfile`, project directories

Set up the project skeleton:

1. Initialize `pyproject.toml` with `uv` as the package manager.
2. Add core dependencies:
   - `sqlalchemy[asyncio]>=2.0`
   - `asyncpg`
   - `alembic`
   - `pydantic>=2.0`
   - `pydantic-settings`
   - `redis[hiredis]`
   - `celery[redis]`
   - `structlog`
3. Add dev dependencies: `pytest`, `pytest-asyncio`, `ruff`, `mypy`, `pre-commit`.
4. Create the directory structure as specified in architecture doc section 4.
5. Add empty `__init__.py` files to all packages.
6. Configure `ruff` and `mypy` in `pyproject.toml`.
7. Set up `pre-commit` hooks for `ruff` and `mypy`.

**Acceptance criteria:**
- `uv sync` installs all dependencies successfully.
- `ruff check src/` passes with no errors.
- Directory structure matches architecture doc section 4.

---

## Task 1.2: Application Settings

**File:** `src/mie/settings.py`

Implement the Pydantic Settings class as specified in architecture doc section 9.2.

Fields:
- `telegram_api_id: int`
- `telegram_api_hash: str`
- `telegram_session_name: str = "mie_session"`
- `bot_token: str`
- `owner_telegram_id: int`
- `aws_region: str = "us-east-1"`
- `bedrock_model_id: str = "us.anthropic.claude-sonnet-4-6-v1"`
- `bedrock_classifier_model_id: str = "us.anthropic.claude-haiku-4-5-20251001"`
- `database_url: str`
- `redis_url: str = "redis://redis:6379/0"`
- Default thresholds: `default_relevance_threshold`, `default_daily_publish_limit`, `default_min_publish_interval_minutes`, `default_quiet_hours_start/end`, `default_publish_delay_min/max`

Load from `.env` file. Create a `.env.example` file with all keys (empty values for secrets).

**Acceptance criteria:**
- Settings load from environment variables and `.env` file.
- Missing required fields raise a clear validation error.
- `.env.example` is committed; `.env` is in `.gitignore`.

---

## Task 1.3: Database Engine & Session Factory

**File:** `src/mie/db/engine.py`

Set up SQLAlchemy 2.0 async engine:

1. Create `async_engine` from `settings.database_url` using `create_async_engine()`.
2. Configure connection pool: `pool_size=20`, `max_overflow=0`.
3. Create `async_session_factory` using `async_sessionmaker`.
4. Implement `get_session()` async context manager for dependency injection.
5. Implement `init_db()` for creating tables (development only — production uses Alembic).

**Acceptance criteria:**
- Engine connects to PostgreSQL with asyncpg driver.
- Sessions are properly opened and closed via context manager.
- Connection pool is limited to 20 connections.

---

## Task 1.4: ORM Models

**File:** `src/mie/db/models.py`

Implement all SQLAlchemy ORM models per SRS section 5.2 and architecture doc section 7:

### Model: `Group`
- Table: `groups`
- Columns: `id` (PK), `telegram_chat_id` (BIGINT, UNIQUE, NOT NULL), `title` (VARCHAR 255), `is_active` (BOOLEAN, default true), `rag_enabled` (BOOLEAN, default false), `daily_publish_limit` (INT, default 5), `created_at` (TIMESTAMPTZ), `updated_at` (TIMESTAMPTZ)

### Model: `Message`
- Table: `messages`
- Columns: `id` (PK), `group_id` (FK → groups.id), `telegram_message_id` (BIGINT, NOT NULL), `user_id` (BIGINT), `username` (VARCHAR 255), `text` (TEXT), `reply_to_message_id` (BIGINT), `has_media` (BOOLEAN, default false), `relevance_score` (FLOAT, nullable), `category` (VARCHAR 50), `is_question` (BOOLEAN), `status` (VARCHAR 20, default 'new'), `created_at` (TIMESTAMPTZ), `processed_at` (TIMESTAMPTZ)
- Indexes: `(group_id, status)`, `(group_id, created_at)`, UNIQUE `(telegram_message_id, group_id)`

### Model: `Draft`
- Table: `drafts`
- Columns: `id` (PK), `message_id` (FK → messages.id, UNIQUE), `generated_text` (TEXT, NOT NULL), `edited_text` (TEXT, nullable), `published_text` (TEXT, nullable), `confidence_score` (FLOAT), `risk_flag` (VARCHAR 50), `status` (VARCHAR 20, default 'pending'), `approval_action` (VARCHAR 20), `bot_message_id` (BIGINT), `approved_at` (TIMESTAMPTZ), `published_at` (TIMESTAMPTZ), `created_at` (TIMESTAMPTZ)
- **Note:** `status` field tracks lifecycle (`pending`/`queued`/`editing`/`published`/`ignored`), while `approval_action` records the owner's decision. See architecture doc section 7.1.

### Model: `ChannelStats`
- Table: `channel_stats`
- Columns: `id` (PK), `group_id` (FK → groups.id), `period_start` (DATE), `period_end` (DATE), `total_messages` (INT), `target_ratio` (FLOAT), `avg_questions_per_day` (FLOAT), `engagement_score` (FLOAT), `expert_score` (FLOAT), `noise_ratio` (FLOAT), `final_score` (FLOAT), `recommendation` (VARCHAR 50), `created_at` (TIMESTAMPTZ)
- Indexes: `(group_id, period_end)`, `(group_id, created_at)`

### Model: `Keyword`
- Table: `keywords`
- Columns: `id` (PK), `word` (VARCHAR 100, UNIQUE, NOT NULL), `is_active` (BOOLEAN, default true), `created_at` (TIMESTAMPTZ)

### Model: `Blacklist`
- Table: `blacklist`
- Columns: `id` (PK), `telegram_user_id` (BIGINT, UNIQUE, NOT NULL), `reason` (VARCHAR 255), `created_at` (TIMESTAMPTZ)

### Model: `Config`
- Table: `config`
- Columns: `key` (VARCHAR 100, PK), `value` (TEXT, NOT NULL — JSON-encoded), `updated_at` (TIMESTAMPTZ)

**All models** must inherit from a common `Base(DeclarativeBase)`.

**Acceptance criteria:**
- All models match the SRS schema + architecture additions.
- Indexes and constraints are declared in `__table_args__`.
- Models use `Mapped[]` and `mapped_column()` (SQLAlchemy 2.0 style).

---

## Task 1.5: Alembic Setup & Initial Migration

**Files:** `alembic/alembic.ini`, `alembic/env.py`, `alembic/versions/`

1. Initialize Alembic with async support (asyncpg).
2. Configure `env.py` to import `mie.db.models.Base` for autogenerate.
3. Point `sqlalchemy.url` to `settings.database_url`.
4. Generate the initial migration that creates all tables from Task 1.4.
5. Verify migration runs successfully against a clean PostgreSQL instance.

**Acceptance criteria:**
- `alembic upgrade head` creates all tables with correct schema.
- `alembic downgrade base` drops all tables cleanly.
- Migration file is deterministic and committed to repo.

---

## Task 1.6: Repository — Groups

**File:** `src/mie/db/repositories/groups.py`

Implement `GroupRepository` with methods:

- `create(data: GroupCreate) -> Group` — insert a new group.
- `get_by_chat_id(chat_id: int) -> Group | None` — find by Telegram chat ID.
- `get_active() -> list[Group]` — return all groups with `is_active=True`.
- `get_active_chat_ids() -> set[int]` — return set of `telegram_chat_id` for active groups (used by listener cache).
- `update(group_id: int, **kwargs) -> Group` — update fields.
- `deactivate(group_id: int) -> None` — set `is_active=False`.

**Acceptance criteria:**
- All methods are async.
- Methods accept and return typed objects (Pydantic schemas or ORM models).
- Unit tests with an in-memory or testcontainers PostgreSQL.

---

## Task 1.7: Repository — Messages

**File:** `src/mie/db/repositories/messages.py`

Implement `MessageRepository` with methods:

- `create(data: MessageCreate) -> Message` — insert a new message.
- `get(message_id: int) -> Message | None` — get by internal ID.
- `get_by_telegram_id(group_id: int, telegram_message_id: int) -> Message | None` — find by Telegram IDs (for dedup).
- `update_status(message_id: int, status: str) -> None` — set message status.
- `update_relevance(message_id: int, relevance: RelevanceResult) -> None` — set `relevance_score`, `category`, `is_question`.
- `get_thread(group_id: int, reply_to_id: int | None, limit: int = 5) -> list[Message]` — follow the reply chain up to `limit` messages.
- `count_by_group_and_date(group_id: int, date: date) -> int` — count messages for a group on a date (for anti-spam).
- `get_replies_count(group_id: int, telegram_message_id: int) -> int` — count replies to a message (for anti-spam).

**Acceptance criteria:**
- `get_thread()` correctly follows `reply_to_message_id` chain.
- Deduplication works via unique constraint on `(telegram_message_id, group_id)`.
- Unit tests cover all methods.

---

## Task 1.8: Repository — Drafts

**File:** `src/mie/db/repositories/drafts.py`

Implement `DraftRepository` with methods:

- `create(data: DraftCreate) -> Draft` — insert a new draft.
- `get(draft_id: int) -> Draft | None` — get by internal ID.
- `get_by_message_id(message_id: int) -> Draft | None` — find by source message.
- `update_status(draft_id: int, status: str) -> None` — update lifecycle status.
- `set_approval(draft_id: int, action: str, edited_text: str | None = None) -> None` — record owner's decision.
- `set_published(draft_id: int, published_text: str) -> None` — record publication.
- `get_queued(group_id: int | None = None) -> list[Draft]` — get all drafts with `status='queued'`, optionally filtered by group.
- `get_pending() -> list[Draft]` — get all drafts with `status='pending'`.
- `count_published_today(group_id: int) -> int` — count publications for a group today (for rate limiting).
- `get_last_published_time() -> datetime | None` — timestamp of the most recent publication across all groups (for global interval check).

**Acceptance criteria:**
- Status transitions are validated (no invalid state changes).
- `count_published_today()` uses correct timezone-aware date boundary.
- Unit tests cover all methods.

---

## Task 1.9: Repository — Keywords, Blacklist, Config

**Files:** `src/mie/db/repositories/keywords.py`, `blacklist.py`, `config.py`

### KeywordRepository
- `get_active() -> list[str]` — return active keyword strings.
- `add(word: str) -> Keyword` — add a keyword (case-insensitive dedup).
- `remove(word: str) -> None` — deactivate a keyword.

### BlacklistRepository
- `is_blocked(telegram_user_id: int) -> bool` — check if user is blocked.
- `add(telegram_user_id: int, reason: str | None) -> Blacklist` — add to blacklist.
- `remove(telegram_user_id: int) -> None` — remove from blacklist.

### ConfigRepository
- `get(key: str, default: Any = None) -> Any` — get a config value, JSON-decoded.
- `set(key: str, value: Any) -> None` — set a config value, JSON-encoded.
- `get_all() -> dict[str, Any]` — get all config as a dict.

**Note:** The `ConfigRepository` should support the in-memory cache with 60-second TTL as described in architecture doc section 9.3. Implement this as a wrapper class or mixin.

**Acceptance criteria:**
- Keyword matching is case-insensitive.
- Config values are correctly JSON-encoded/decoded.
- Config cache expires after 60 seconds.
- Unit tests for all repositories.

---

## Task 1.10: Repository — Channel Stats

**File:** `src/mie/db/repositories/channel_stats.py`

Implement `ChannelStatsRepository`:

- `create(data: ChannelStatsCreate) -> ChannelStats` — insert analysis results.
- `get_latest(group_id: int) -> ChannelStats | None` — get the most recent analysis for a group.
- `get_all_latest() -> list[ChannelStats]` — get the most recent analysis for each active group.

**Acceptance criteria:**
- `get_latest()` correctly picks the most recent `created_at`.
- Unit tests cover all methods.
