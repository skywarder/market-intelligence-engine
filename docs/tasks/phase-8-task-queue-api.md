# Phase 8 — Task Queue (Celery) & Health API (FastAPI)

**Dependencies:** All previous phases (1–7)
**Estimated duration:** 2–3 days
**Modules:** `src/mie/tasks/`, `src/mie/api/`

---

## Task 8.1: Celery App Configuration

**File:** `src/mie/tasks/__init__.py`

Set up the Celery application:

```python
from celery import Celery

celery_app = Celery("mie")
celery_app.config_from_object({
    "broker_url": settings.redis_url,
    "result_backend": settings.redis_url,
    "task_serializer": "json",
    "result_serializer": "json",
    "accept_content": ["json"],
    "task_acks_late": True,           # Ensure tasks survive worker restarts
    "worker_prefetch_multiplier": 1,  # Solo pool, one task at a time
})
```

Key configuration per ADR-6:
- Worker uses `-P solo` pool (single-threaded).
- Each task calls `asyncio.run(async_handler())` to bridge sync Celery with async code.
- `task_acks_late = True` — tasks are acknowledged after completion, not on receipt. This prevents task loss on worker crash.
- Dead letter queue: tasks that fail after all retries are routed to `mie_dlq`.

**Acceptance criteria:**
- Celery app initializes correctly with Redis broker.
- Configuration matches architecture doc ADR-6.
- DLQ routing is configured.

---

## Task 8.2: Message Processing Task

**File:** `src/mie/tasks/processing.py`

Implement the `process_message` Celery task:

```python
@celery_app.task(bind=True, max_retries=3, default_retry_delay=5)
def process_message(self, message_id: int):
    """Process a single message through the full pipeline."""
    try:
        asyncio.run(_process_message(message_id))
    except Exception as exc:
        self.retry(exc=exc)
```

This task wraps the pipeline from Phase 4 (`processing/pipeline.py`):
1. Bridge: `asyncio.run()` creates a new event loop per task invocation (ADR-6).
2. Initialize DB session within the async context.
3. Call `pipeline.process_message(message_id)`.
4. Handle retries on transient errors (DB connection, LLM timeout).
5. On final failure: move to DLQ, log error.

**Acceptance criteria:**
- Task executes the full processing pipeline.
- Retries work on transient errors (max 3).
- DLQ catches permanently failed tasks.
- DB sessions are properly opened and closed per task.

---

## Task 8.3: Publishing Task

**File:** `src/mie/tasks/publishing.py`

Implement the `publish_draft` Celery task:

```python
@celery_app.task(bind=True, max_retries=2, default_retry_delay=30)
def publish_draft(self, draft_id: int):
    """Publish an approved draft (used as fallback, primary path is Redis pub/sub)."""
    asyncio.run(_publish_draft(draft_id))
```

Also implement the edit timeout task:

```python
@celery_app.task
def edit_timeout(draft_id: int):
    """Revert a draft to pending if edit was not completed within 30 minutes."""
    asyncio.run(_edit_timeout(draft_id))
```

The `edit_timeout` task:
1. Check if `draft.status` is still `editing`.
2. If yes: set `draft.status = 'pending'`, notify owner: "Edit timed out. Draft returned to pending."
3. If no (owner already sent edited text): do nothing.

**Acceptance criteria:**
- Publish task works as a fallback mechanism.
- Edit timeout correctly reverts drafts after 30 minutes.
- Idempotent: running the timeout task twice doesn't cause issues.

---

## Task 8.4: Channel Analysis Task

**File:** `src/mie/tasks/analysis.py`

Implement the `analyze_channel` Celery task:

```python
@celery_app.task(bind=True, max_retries=1, time_limit=1200)  # 20 min hard limit
def analyze_channel(self, group_id: int):
    """Run full channel quality analysis."""
    asyncio.run(_analyze_channel(group_id))
```

This wraps the analyzer orchestrator from Phase 7 (Task 7.5):
1. Publish download request to Redis `mie:backfill`.
2. Wait for `mie:backfill_done` (up to 15 minutes).
3. Classify, compute metrics, persist, send report.

Set `time_limit=1200` (20 minutes) to prevent runaway tasks.

**Acceptance criteria:**
- Analysis task coordinates with the listener via Redis.
- Hard time limit prevents indefinite blocking.
- Results are persisted and reported.

---

## Task 8.5: Periodic Tasks (Celery Beat Schedule)

**File:** `src/mie/tasks/periodic.py`

Configure the Celery beat schedule:

```python
celery_app.conf.beat_schedule = {
    "weekly-reanalysis": {
        "task": "mie.tasks.analysis.reanalyze_all_channels",
        "schedule": crontab(day_of_week=1, hour=3, minute=0),  # Monday 3:00 AM
    },
    "daily-dlq-report": {
        "task": "mie.tasks.periodic.report_dlq_size",
        "schedule": crontab(hour=9, minute=0),  # Daily 9:00 AM
    },
    "daily-stats-summary": {
        "task": "mie.tasks.periodic.daily_stats_summary",
        "schedule": crontab(hour=21, minute=0),  # Daily 9:00 PM
    },
}
```

### Task: `reanalyze_all_channels` (FR-31)
- Get all active groups.
- Dispatch `analyze_channel` for each group.
- Stagger dispatches (add countdown/delay between groups to avoid overloading).

### Task: `report_dlq_size`
- Check the dead letter queue size.
- If non-empty, notify the owner via Bot: "DLQ has N failed tasks. Run /status for details."

### Task: `daily_stats_summary`
- Query DB for today's stats: messages processed, drafts generated, published, filtered.
- Send summary to owner via Bot.

**Acceptance criteria:**
- Beat schedule is correctly configured.
- Weekly re-analysis dispatches tasks for all active groups.
- DLQ report alerts owner when there are failed tasks.
- Daily summary provides useful operational metrics.

---

## Task 8.6: FastAPI Health & Metrics API

**Files:** `src/mie/api/app.py`, `src/mie/api/routes.py`

Implement the lightweight FastAPI application:

### `/health` endpoint
Health check as specified in architecture doc section 10.4:

```json
{
    "status": "healthy",
    "checks": {
        "database": "ok",
        "redis": "ok",
        "listener": "ok",
        "celery_worker": "ok"
    }
}
```

Checks:
1. **Database:** Execute `SELECT 1` via SQLAlchemy.
2. **Redis:** Execute `PING`.
3. **Listener:** Check a Redis flag set periodically by the listener (e.g., key `mie:listener_heartbeat` with 120s TTL).
4. **Celery worker:** Use `celery_app.control.inspect().ping()`.

Return HTTP 200 if all checks pass, HTTP 503 if any check fails.

Docker Compose `healthcheck` uses this endpoint.

### `/metrics` endpoint
Processing metrics:

```json
{
    "messages_processed_today": 150,
    "drafts_generated_today": 12,
    "published_today": 8,
    "filtered_today": 130,
    "queue_size": 3,
    "active_groups": 25,
    "avg_llm_latency_ms": 2300
}
```

**Acceptance criteria:**
- `/health` returns correct status based on component checks.
- `/metrics` returns accurate counts from DB.
- Docker healthcheck integrates with the `/health` endpoint.
- Listener heartbeat mechanism works.

---

## Task 8.7: API Entry Point

**File:** `src/mie/api/__main__.py`

Implement `python -m mie.api` entry point:

1. Initialize settings.
2. Initialize DB engine.
3. Initialize Redis connection.
4. Start uvicorn: `uvicorn mie.api.app:app --host 0.0.0.0 --port 8000`.

Also usable via command: `uvicorn mie.api.app:app`.

**Acceptance criteria:**
- API starts on port 8000.
- Health and metrics endpoints respond correctly.
