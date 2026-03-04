# Phase 6 — Publisher: Rate Limiter, Queue, Sender

**Dependencies:** Phase 1 (DB repositories), Phase 3 (Telethon client in listener)
**Estimated duration:** 2 days
**Modules:** `src/mie/publisher/`

---

## Task 6.1: Rate Limiter

**File:** `src/mie/publisher/rate_limiter.py`

Implement `RateLimiter` class as specified in architecture doc section 5.7:

```python
class RateLimiter:
    async def can_publish(self, group_id: int) -> tuple[bool, datetime | None]:
        """
        Returns (allowed, earliest_allowed_time).
        If not allowed, earliest_allowed_time indicates when publishing will be possible.
        """
```

Three checks in order:

### 1. Quiet hours (FR-21)
- No publishing between `quiet_hours_start` and `quiet_hours_end` (from config).
- Uses the `timezone` config parameter (default: `Europe/Moscow`) to evaluate local time.
- If in quiet hours, `earliest_allowed_time` = next `quiet_hours_end`.
- Messages approved during quiet hours are queued for `quiet_hours_end`.

### 2. Per-group daily limit (FR-19)
- Maximum publications per group per day: `group.daily_publish_limit` (default 5).
- Count publications for this group today via `DraftRepository.count_published_today()`.
- If limit reached, `earliest_allowed_time` = next midnight (00:00 in configured timezone).

### 3. Global minimum interval (FR-20)
- Minimum 10 minutes between any two publications across ALL groups.
- Check `DraftRepository.get_last_published_time()`.
- If last publication was less than 10 minutes ago, `earliest_allowed_time` = last + 10 min.

**Acceptance criteria:**
- All three checks work correctly with configurable thresholds.
- Timezone handling is correct (using `zoneinfo` / `pytz`).
- Returns the earliest allowed time when blocked.
- Unit tests cover each check independently and combined scenarios.

---

## Task 6.2: Publication Queue Manager

**File:** `src/mie/publisher/queue.py`

Implement `PublicationQueue` class:

```python
class PublicationQueue:
    async def enqueue(self, draft_id: int) -> None:
        """Mark draft as queued in DB."""

    async def get_publishable(self) -> list[Draft]:
        """Get queued drafts that can be published now (pass rate limiter)."""

    async def drain(self) -> list[int]:
        """Process all publishable drafts. Returns list of published draft IDs."""
```

Logic:
1. `enqueue()` — set `draft.status = 'queued'`.
2. `get_publishable()` — query all `status='queued'` drafts, filter through rate limiter.
3. `drain()` — called periodically (every 60s from the listener). For each publishable draft:
   - Call the sender (Task 6.3).
   - Update status to `published`.
   - Return the list of published draft IDs.

**Acceptance criteria:**
- Queue correctly manages draft states.
- Rate limiter is consulted before publishing.
- Concurrent calls to `drain()` don't cause double-publishing.

---

## Task 6.3: Telegram Sender

**File:** `src/mie/publisher/sender.py`

Implement `TelegramSender` class:

```python
class TelegramSender:
    def __init__(self, client: TelegramClient):
        self.client = client

    async def send(self, draft: Draft) -> bool:
        """Send a draft to the Telegram group. Returns True on success."""
```

Steps per FR-16 and FR-22:

1. **Random delay:** Sleep for a random duration between `publish_delay_min` (default 30s) and `publish_delay_max` (default 120s) from config. This simulates human behavior.
2. **Resolve target:** Look up the original message's `group.telegram_chat_id` and `message.telegram_message_id`.
3. **Determine text:** Use `draft.edited_text` if available, otherwise `draft.generated_text`.
4. **Send message:** Call `client.send_message(chat_id, text, reply_to=message_id)`.
5. **Update draft:** Set `draft.published_text`, `draft.published_at`, `draft.status = 'published'`.
6. **Error handling:**
   - `FloodWaitError` — sleep for the wait time, retry once, then re-queue.
   - `ChatWriteForbiddenError` — mark draft as failed, alert owner: "Cannot write to [group]. Check permissions."
   - Account restriction/ban (FR-23) — immediately alert owner via Bot, queue all pending drafts (don't discard), stop publishing, attempt reconnection with exponential backoff.

**Acceptance criteria:**
- Random delay is applied before every send.
- Message is sent as a reply to the original.
- Edited text takes precedence over generated text.
- All error types are handled per spec.
- Ban triggers immediate owner alert and graceful degradation.
- Unit tests with mocked Telethon client.

---

## Task 6.4: Rate Limiter Unit Tests

**File:** `tests/unit/test_rate_limiter.py`

Write comprehensive tests:

1. **Quiet hours:**
   - During quiet hours → blocked, earliest time = quiet_hours_end.
   - Outside quiet hours → allowed.
   - Edge cases: exactly at boundary times.
   - Different timezone configurations.

2. **Per-group daily limit:**
   - Under limit → allowed.
   - At limit → blocked.
   - Different limits per group.
   - Day rollover resets count.

3. **Global interval:**
   - No previous publication → allowed.
   - Last publication > 10 min ago → allowed.
   - Last publication < 10 min ago → blocked, earliest time = last + 10 min.

4. **Combined:**
   - Multiple rules blocking simultaneously → earliest time is the latest of all.
   - All rules pass → allowed.

**Acceptance criteria:**
- All tests pass.
- Edge cases for timezone and day boundaries are covered.
