# Phase 3 — Telegram Listener: Telethon Client & Handlers

**Dependencies:** Phase 1 (settings, DB repositories)
**Estimated duration:** 2–3 days
**Modules:** `src/mie/listener/`

---

## Task 3.1: Telethon Client Setup

**File:** `src/mie/listener/client.py`

Implement Telethon client initialization and session management:

1. Create `TelegramClient` using `settings.telegram_api_id`, `settings.telegram_api_hash`, and `settings.telegram_session_name`.
2. Session file stored in `/app/sessions/` directory (Docker volume).
3. Implement `start_client()`:
   - Call `client.start()`.
   - Handle `AuthKeyUnregisteredError` — log critical error and alert owner via Bot API (standalone `aiogram.Bot` instance, not the Dispatcher).
4. Implement `stop_client()` for graceful shutdown.
5. Connection resilience:
   - Telethon has built-in reconnection.
   - On `ConnectionError` — exponential backoff (1s, 2s, 4s, ..., max 60s).
   - On account restriction — stop publishing, alert owner, keep listening if possible.
6. Maintain an in-memory set of active group chat IDs, refreshed every 60 seconds from DB via `GroupRepository.get_active_chat_ids()`.

**Acceptance criteria:**
- Client connects to Telegram successfully with valid credentials.
- Session file persists across restarts.
- Active groups cache refreshes automatically.
- Connection errors trigger exponential backoff.

---

## Task 3.2: Message Event Handlers

**File:** `src/mie/listener/handlers.py`

Implement the `NewMessage` event handler as specified in architecture doc section 5.1:

```python
@client.on(events.NewMessage)
async def on_new_message(event):
    # 1. Check if chat is in active groups (cached set)
    # 2. Skip non-text messages (media without caption, stickers, voice)
    # 3. Persist raw message to DB
    # 4. Dispatch Celery task: process_message.delay(msg.id)
```

Detailed requirements:

1. **Active group check:** Use the cached set from Task 3.1. If `event.chat_id` is not in the set, return immediately.
2. **Text extraction** — implement `extract_text(message)`:
   - Message with text → return text.
   - Message with media AND caption → return caption (FR-4).
   - Message with media but NO caption → return `None` (skip).
   - Voice messages, stickers, animations (GIF) → return `None` (skip).
3. **Message persistence:** Map Telethon event to `MessageCreate` schema:
   - `chat_id` → resolve to internal `group_id` via cached mapping.
   - `message_id` → `telegram_message_id`.
   - `from_id` → `user_id`.
   - `sender.username` → `username` (may be None).
   - Extracted text → `text`.
   - `reply_to_msg_id` → `reply_to_message_id`.
   - `media` presence → `has_media`.
   - `date` → `created_at`.
4. **Deduplication:** Handle the unique constraint on `(telegram_message_id, group_id)` — if the message already exists, skip silently.
5. **Celery dispatch:** Call `process_message.delay(msg.id)` to offload processing to the worker. Import the task lazily to avoid circular imports.

**Acceptance criteria:**
- Only messages from active groups are processed.
- Media-only messages are correctly skipped.
- Messages are persisted to DB with all required fields.
- Duplicate messages are handled gracefully.
- Processing is dispatched asynchronously via Celery.

---

## Task 3.3: Redis Pub/Sub Subscriber

**File:** `src/mie/listener/handlers.py` (or separate `pubsub.py`)

The listener must subscribe to two Redis channels (architecture doc section 8.4):

### Channel: `mie:publish`
- Receives: draft ID (int) when the owner approves a draft via the bot.
- Action: Look up the draft, check rate limits, apply random delay (30–120s), send via Telethon as a reply to the original message.
- If rate-limited: draft stays `queued` in DB; the periodic queue drainer handles it later.

### Channel: `mie:backfill`
- Receives: JSON `{"group_id": int, "task_id": str}` when the worker requests a history download for channel analysis.
- Action: Download up to 10,000 messages (30 days) via `client.iter_messages()`, store to DB, then publish completion to `mie:backfill_done` with `{"group_id": int, "task_id": str, "count": int}`.
- Handle `FloodWaitError` with sleep.

**Implementation:**
- Run the subscriber as a concurrent asyncio task alongside the event loop.
- Use `aioredis` or `redis.asyncio` for async pub/sub.

**Acceptance criteria:**
- Listener subscribes to both channels on startup.
- Publish commands trigger Telethon message sending.
- Backfill commands trigger history download.
- Errors are logged and don't crash the listener.

---

## Task 3.4: Periodic Queue Drainer

**File:** `src/mie/listener/handlers.py`

Implement a periodic asyncio task that runs every 60 seconds:

1. Query DB for all drafts with `status='queued'`.
2. For each draft, check rate limits (via the rate limiter from Phase 6, or a placeholder).
3. If allowed: apply random delay, send via Telethon, update status to `published`.
4. If not allowed: skip, will be retried next cycle.

This handles drafts that were approved but couldn't be published immediately due to rate limits.

**Acceptance criteria:**
- Runs every 60 seconds without blocking message ingestion.
- Correctly drains queued drafts when rate limits allow.
- Does not double-publish (uses DB status as lock).

---

## Task 3.5: Listener Entry Point

**File:** `src/mie/listener/__main__.py`

Implement the `python -m mie.listener` entry point:

1. Initialize settings.
2. Initialize DB engine and session factory.
3. Start the Telethon client.
4. Register event handlers.
5. Start Redis pub/sub subscriber as an asyncio task.
6. Start the periodic queue drainer as an asyncio task.
7. Run until disconnected or SIGTERM.
8. Graceful shutdown: stop client, close DB connections, close Redis.

**Acceptance criteria:**
- `python -m mie.listener` starts the listener process.
- Graceful shutdown on SIGTERM/SIGINT.
- All async tasks run concurrently without blocking each other.
