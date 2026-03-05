# Phase 9 — Deployment: Docker Compose, Infrastructure, E2E Testing

**Dependencies:** All previous phases (1–8)
**Estimated duration:** 3–5 days
**Modules:** `docker-compose.yml`, `Dockerfile`, deployment configs

---

## Task 9.1: Dockerfile

**File:** `Dockerfile`

Create a multi-stage Dockerfile:

### Stage 1: Builder
```dockerfile
FROM python:3.12-slim AS builder
# Install uv
# Copy pyproject.toml and uv.lock
# Install dependencies
```

### Stage 2: Runtime
```dockerfile
FROM python:3.12-slim
# Copy installed packages from builder
# Copy source code
# Set working directory
# No CMD — each service specifies its own via docker-compose
```

Requirements:
- Use `python:3.12-slim` as base.
- Install `uv` for dependency management.
- Multi-stage build to minimize image size.
- Non-root user for security.
- `/app/sessions/` directory for Telethon session files.

**Acceptance criteria:**
- Image builds successfully.
- Image size is reasonable (< 500 MB).
- Non-root user is configured.
- All five services (listener, bot, worker, beat, api) can run from the same image.

---

## Task 9.2: Docker Compose

**File:** `docker-compose.yml`

Implement the full Docker Compose configuration as specified in architecture doc section 11.2:

### Services

| Service | Command | Dependencies | Restart |
|---------|---------|-------------|---------|
| `postgres` | PostgreSQL 15 (pgvector image) | — | always |
| `redis` | Redis 7 with AOF persistence | — | always |
| `listener` | `python -m mie.listener` | postgres, redis | always |
| `bot` | `python -m mie.bot` | postgres, redis | always |
| `worker` | `celery -A mie.tasks worker -l info -P solo` | postgres, redis | always |
| `beat` | `celery -A mie.tasks beat -l info` | redis | always |
| `api` | `uvicorn mie.api.app:app --host 0.0.0.0 --port 8099` | postgres, redis | unless-stopped |

### Volumes
- `pg_data` — PostgreSQL data.
- `redis_data` — Redis AOF persistence.
- `session_data` — Telethon `.session` file.

### Health checks
- `postgres`: `pg_isready -U mie`
- `redis`: `redis-cli ping`
- `api`: `curl -f http://localhost:8099/health`

### Environment
- All services use `env_file: .env`.
- PostgreSQL uses `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD` from `.env`.

### Network
- All services on a single internal Docker network.
- Only `api` exposes port 8099 externally.

**Acceptance criteria:**
- `docker compose up` starts all services.
- Services start in the correct order (health check dependencies).
- Data persists across `docker compose down` / `docker compose up`.
- Only the API port is exposed externally.

---

## Task 9.3: Database Migration on Startup

**File:** `docker-compose.yml` or entrypoint script

Ensure Alembic migrations run before the application services start:

Option A: Add a `migrate` service that runs `alembic upgrade head` and exits before other services start.

Option B: Add an entrypoint script that checks for pending migrations.

**Acceptance criteria:**
- Fresh deployment creates all tables automatically.
- Subsequent deployments apply only new migrations.
- Migration failures prevent service startup.

---

## Task 9.4: Environment Configuration

**File:** `.env.example`, `docs/deployment.md` (optional)

Create a complete `.env.example` with all required variables:

```env
# Telegram
TELEGRAM_API_ID=
TELEGRAM_API_HASH=
TELEGRAM_SESSION_NAME=mie_session
BOT_TOKEN=
OWNER_TELEGRAM_ID=

# AWS
AWS_ACCESS_KEY_ID=
AWS_SECRET_ACCESS_KEY=
AWS_REGION=us-east-1
BEDROCK_MODEL_ID=us.anthropic.claude-sonnet-4-6-v1
BEDROCK_CLASSIFIER_MODEL_ID=us.anthropic.claude-haiku-4-5-20251001

# Database
DATABASE_URL=postgresql+asyncpg://mie:password@postgres:5432/mie
POSTGRES_DB=mie
POSTGRES_USER=mie
POSTGRES_PASSWORD=

# Redis
REDIS_URL=redis://redis:6379/0
```

Verify `.env` is in `.gitignore`.

**Acceptance criteria:**
- `.env.example` contains all required variables.
- `.env` is gitignored.
- Application fails with clear error messages for missing required variables.

---

## Task 9.5: Logging Configuration

**Files:** applicable across all services

Configure `structlog` for structured JSON logging as specified in architecture doc section 11.3:

1. Configure `structlog` with JSON renderer for production, console renderer for development.
2. Add standard fields: `timestamp`, `level`, `service` (listener/bot/worker/api), `event`.
3. Log key events:
   - Message received (listener).
   - Processing started/completed/filtered (worker).
   - Draft generated (worker).
   - Approval action (bot).
   - Publication sent/failed (listener).
   - LLM call latency (worker).
   - Error/retry events.
4. Logs go to stdout — Docker captures them.
5. Configure Docker logging driver for local file rotation (in `docker-compose.yml`).

**Acceptance criteria:**
- All services produce structured JSON logs.
- Key events are logged with relevant context.
- Docker captures and rotates logs.

---

## Task 9.6: Telethon Session Bootstrap

Document and implement the first-run authentication flow:

1. Telethon requires interactive phone + code authentication on first run.
2. Create a bootstrap script (`scripts/auth_telegram.py`) that:
   - Prompts for phone number.
   - Sends auth code.
   - Creates the `.session` file in the correct volume location.
3. Document the process: run the script before `docker compose up`.

**Acceptance criteria:**
- Script creates a valid session file.
- Session file is stored in the Docker volume.
- Subsequent container starts reuse the session without re-auth.

---

## Task 9.7: Integration Tests

**Files:** `tests/integration/test_pipeline.py`, `tests/integration/test_approval_flow.py`

### test_pipeline.py
Full pipeline integration test:
1. Set up test DB (testcontainers-postgres).
2. Seed a group, keywords, and config.
3. Create a test message.
4. Mock LLM responses (relevance → relevant, draft → generated text).
5. Run the pipeline.
6. Assert: message status is `draft`, draft exists with correct fields, notification was sent.

### test_approval_flow.py
Approval flow integration test:
1. Set up test DB with a draft in `pending` status.
2. Simulate Publish callback.
3. Assert: draft status is `queued`, Redis publish was called.
4. Simulate Edit callback.
5. Assert: draft status is `editing`.
6. Simulate text input.
7. Assert: draft has edited_text, status is `queued`.
8. Simulate Ignore callback.
9. Assert: draft status is `ignored`.

**Acceptance criteria:**
- Integration tests pass with testcontainers.
- Pipeline is tested end-to-end (without real Telegram or LLM).
- Approval flow covers all three actions.

---

## Task 9.8: E2E Smoke Test Checklist

Manual E2E testing checklist (no automation — real Telegram and LLM):

1. [ ] Start all services: `docker compose up`.
2. [ ] Verify `/health` returns all OK.
3. [ ] Add a test group via `/addgroup`.
4. [ ] Send a relevant message in the test group.
5. [ ] Verify the message is ingested (check DB or logs).
6. [ ] Verify a draft notification arrives in the bot chat.
7. [ ] Tap **Publish** — verify the answer appears in the group.
8. [ ] Test **Edit** flow — verify edited text is published.
9. [ ] Test **Ignore** flow.
10. [ ] Verify rate limiting (publish 5 times, confirm 6th is queued).
11. [ ] Verify quiet hours (set quiet hours to current time, confirm queuing).
12. [ ] Run `/analyze` on the test group — verify report arrives.
13. [ ] Run `/status` — verify system health info.
14. [ ] Run `/keywords add/remove` — verify keyword changes take effect.
15. [ ] Stop and restart services — verify no data loss.
16. [ ] Check logs for structured JSON output.

**Acceptance criteria:**
- All checklist items pass.
- System is ready for production deployment.
