# Phase 5 — Approval Bot: Approval Flow & Admin Commands

**Dependencies:** Phase 1 (DB repositories)
**Estimated duration:** 3–4 days
**Modules:** `src/mie/bot/`

---

## Task 5.1: Bot Initialization & Auth Middleware

**Files:** `src/mie/bot/app.py`, `src/mie/bot/middleware.py`

### Bot initialization (`app.py`)
1. Create `aiogram.Bot` instance with `settings.bot_token`.
2. Create `Dispatcher` with `DefaultBotProperties(parse_mode="HTML")`.
3. Set up routers for each handler group.
4. Use long polling (not webhooks) for MVP (ADR-2).
5. Register startup/shutdown hooks for DB and Redis connections.

### Auth middleware (`middleware.py`)
Implement `OwnerAuthMiddleware` as specified in architecture doc section 8.2:

```python
class OwnerAuthMiddleware(BaseMiddleware):
    async def __call__(self, handler, event, data):
        if event.from_user.id != settings.OWNER_TELEGRAM_ID:
            return  # silently ignore non-owner messages
        return await handler(event, data)
```

Apply to all routers.

**Acceptance criteria:**
- Bot starts with long polling.
- Non-owner messages are silently ignored.
- All handlers are registered and routable.

---

## Task 5.2: Inline Keyboards

**File:** `src/mie/bot/keyboards.py`

Implement keyboard factories for the approval flow:

### Approval keyboard
Three inline buttons for draft notifications (FR-15):
- **Publish** — callback data: `approve:publish:{draft_id}`
- **Edit** — callback data: `approve:edit:{draft_id}`
- **Ignore** — callback data: `approve:ignore:{draft_id}`

### Confirmation keyboard
For destructive operations:
- **Confirm** / **Cancel**

### Utility functions
- `parse_approval_callback(data: str) -> tuple[str, int]` — parse action and draft_id from callback data.

**Acceptance criteria:**
- Keyboards render correctly in Telegram.
- Callback data is parseable and unique per draft.

---

## Task 5.3: Approval Flow Handlers

**File:** `src/mie/bot/handlers/approval.py`

Implement the approval state machine from architecture doc section 5.6:

### Publish callback (FR-16)
When the owner taps **Publish**:
1. Set `draft.approval_action = 'publish'`, `draft.approved_at = now()`.
2. Set `draft.status = 'queued'`.
3. Publish draft ID to Redis channel `mie:publish` (triggers the listener to send).
4. Update the bot message: replace buttons with "Queued for publishing".

### Edit callback (FR-17)
When the owner taps **Edit**:
1. Set `draft.status = 'editing'`.
2. Reply: "Send the corrected text."
3. Register an FSM state to wait for the owner's next message.
4. Schedule a Celery task with 30-minute ETA (edit timeout).
5. When corrected text is received:
   - Save `draft.edited_text`.
   - Set `draft.approval_action = 'edit'`, `draft.approved_at = now()`.
   - Set `draft.status = 'queued'`.
   - Publish to `mie:publish`.
   - Cancel the timeout task.
6. On timeout (30 minutes, no response):
   - Revert `draft.status = 'pending'`.
   - Notify: "Edit timed out. Draft returned to pending."

### Ignore callback (FR-18)
When the owner taps **Ignore**:
1. Set `draft.approval_action = 'ignore'`, `draft.status = 'ignored'`.
2. Update the bot message: replace buttons with "Ignored".

**Acceptance criteria:**
- All three actions work correctly and update DB state.
- Edit flow handles timeout correctly (30 min).
- Redis publish triggers correctly on Publish/Edit.
- Bot messages are updated after action (buttons removed, status shown).
- FSM state for edit is properly managed (no conflicts with other operations).

---

## Task 5.4: Group Management Commands

**File:** `src/mie/bot/handlers/groups.py`

Implement commands per FR-32:

### `/addgroup <chat_id or invite_link>`
1. Parse the input (numeric chat ID or invite link).
2. If invite link: resolve to chat ID via Telethon (publish request to a Redis channel for the listener to resolve, or use Bot API if the bot is a member).
3. Create group in DB via `GroupRepository.create()`.
4. If `auto_analyze_on_add` config is enabled, trigger channel analysis (Celery task).
5. Reply: "Group added: [title]. Analysis started." or "Group added: [title]."

### `/removegroup <chat_id>`
1. Deactivate group via `GroupRepository.deactivate()`.
2. Reply: "Group deactivated: [title]."

### `/listgroups`
1. Get all active groups with latest channel scores.
2. Format as a list:
   ```
   Active groups:
   1. [title] (score: 75/100, daily limit: 5)
   2. [title] (score: ---, daily limit: 3)
   ```

**Acceptance criteria:**
- Groups are correctly added and deactivated in DB.
- `/listgroups` shows scores when available.
- Input validation for chat ID format.

---

## Task 5.5: Keyword & Blacklist Commands

**File:** `src/mie/bot/handlers/keywords.py`

Implement commands per FR-33:

### `/keywords`
Show the current active keyword list.

### `/keywords add <word>`
Add a keyword. Reply: "Keyword added: [word]."

### `/keywords remove <word>`
Deactivate a keyword. Reply: "Keyword removed: [word]."

### `/blacklist add <user_id>`
Block a user. Reply: "User [user_id] blacklisted."

### `/blacklist remove <user_id>`
Unblock a user. Reply: "User [user_id] removed from blacklist."

**Acceptance criteria:**
- Keywords and blacklist entries are managed correctly in DB.
- Duplicate keywords are handled gracefully.
- Invalid user IDs produce a clear error message.

---

## Task 5.6: Configuration Commands

**File:** `src/mie/bot/handlers/config.py`

Implement commands per FR-33:

### `/setlimit <group_id> <N>`
Set the daily publish limit for a group. Update `groups.daily_publish_limit`.

### `/setthreshold <param> <value>`
Update a config parameter. Supported params:
- `relevance` → `relevance_threshold`
- `max_replies` → `max_thread_replies`
- `max_age` → `max_message_age_hours`
- `min_length` → `min_message_length`
- `quiet_start` → `quiet_hours_start`
- `quiet_end` → `quiet_hours_end`
- `timezone` → `timezone`

Validate value ranges before saving.

### `/rag on/off [group_id]`
Toggle RAG globally or per group. If `group_id` is specified, update `groups.rag_enabled`. Otherwise, update the global config.

### `/autoanalyze on/off`
Toggle auto-analysis on group add.

**Acceptance criteria:**
- All config changes persist to DB.
- Invalid values produce clear error messages.
- Changes take effect within 60 seconds (config cache TTL).

---

## Task 5.7: Queue Management Commands

**File:** `src/mie/bot/handlers/queue.py`

Implement commands per FR-34:

### `/queue`
Show pending publications:
```
Pending publications: 3
1. [group] — "First 50 chars of draft..." (queued 10 min ago)
2. [group] — "First 50 chars of draft..." (queued 5 min ago)
3. [group] — "First 50 chars of draft..." (queued 2 min ago)
```

### `/queue flush`
Publish all queued drafts (respecting rate limits). Trigger immediate processing by publishing each draft ID to `mie:publish`.

### `/queue clear`
Discard all queued drafts. Set status to `ignored`. Ask for confirmation first.

**Acceptance criteria:**
- Queue status is accurately reported.
- Flush respects rate limits.
- Clear requires confirmation.

---

## Task 5.8: Analysis & Status Commands

**Files:** `src/mie/bot/handlers/analysis.py`, `src/mie/bot/handlers/status.py`

### `/analyze <group_id>` (FR-33)
Trigger manual channel analysis. Dispatch `analyze_channel` Celery task.
Reply: "Analysis started for [group title]. Results will be sent when complete."

### `/autoanalyze on/off` (FR-33)
Toggle auto-analysis.

### `/status` (FR-33)
System health report:
```
System Status:
- Listener: connected / disconnected
- Queue size: N pending publications
- Today's stats:
  - Messages processed: X
  - Drafts generated: Y
  - Published: Z
  - Filtered: W
- Active groups: N
```

Query DB for counts. Check Redis for listener status flag.

**Acceptance criteria:**
- Analysis triggers correctly.
- Status shows accurate real-time data.

---

## Task 5.9: Bot Entry Point

**File:** `src/mie/bot/__main__.py`

Implement `python -m mie.bot` entry point:

1. Initialize settings.
2. Initialize DB engine and session factory.
3. Initialize Redis connection.
4. Create Bot and Dispatcher.
5. Register all routers and middleware.
6. Start long polling.
7. Graceful shutdown on SIGTERM.

**Acceptance criteria:**
- `python -m mie.bot` starts the bot process.
- All commands are registered and responsive.
- Graceful shutdown.
