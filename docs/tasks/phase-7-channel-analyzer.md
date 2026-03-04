# Phase 7 — Channel Analyzer: Backfill, Classification, Metrics, Report

**Dependencies:** Phase 1 (DB repositories), Phase 2 (LLM integration)
**Estimated duration:** 5–7 days
**Modules:** `src/mie/analyzer/`

---

## Task 7.1: History Backfill Download

**File:** `src/mie/analyzer/backfill.py`

Implement `BackfillDownloader` class for history download (FR-25):

```python
class BackfillDownloader:
    async def download(self, client: TelegramClient, group_id: int) -> int:
        """Download message history. Returns count of downloaded messages."""
```

**Note:** This code runs in the **listener** container (not the worker), triggered via Redis pub/sub `mie:backfill` channel. The listener calls this function when it receives a backfill request.

Steps:
1. Resolve `group.telegram_chat_id` from DB.
2. Call `client.iter_messages(chat, offset_date=now - timedelta(days=30))` with a limit of 10,000 messages.
3. For each message:
   - Extract text (same logic as listener: skip media-only, stickers, voice).
   - Store to `messages` table. Use the existing `MessageRepository.create()` — deduplication via unique constraint handles re-downloads.
4. Handle `FloodWaitError`: sleep for the required duration, then continue.
5. Track progress: log every 500 messages.
6. On completion, publish to Redis `mie:backfill_done` with `{"group_id": group_id, "task_id": task_id, "count": count}`.

**Performance constraint (NFR):** Backfill of 10,000 messages must complete within 10 minutes. This is achievable since `iter_messages` batches internally.

**Acceptance criteria:**
- Downloads up to 10,000 messages or 30 days of history.
- FloodWaitError is handled gracefully.
- Messages are persisted to DB with deduplication.
- Does NOT block the listener's message ingestion (both are async tasks).
- Completion signal is published to Redis.

---

## Task 7.2: Batch Message Classifier

**File:** `src/mie/analyzer/classifier.py`

Implement `BatchClassifier` class (FR-27):

```python
class BatchClassifier:
    async def classify_batch(self, messages: list[Message]) -> list[BatchClassificationItem]:
        """Classify a batch of 50–100 messages via LLM."""
```

Steps:
1. **Pre-filter** (cost optimization per architecture doc section 5.8):
   - Messages shorter than 150 characters → skip LLM, classify as not relevant.
   - Messages without `?` and without question words (Russian: кто, что, где, когда, как, почему, зачем, сколько) → skip LLM, classify as not relevant.
2. Build the batch classification prompt using `PromptManager.render_batch_classification_prompt()`.
3. Call `BedrockLLM.invoke_classifier()` (cheap model).
4. Parse the structured JSON response into `list[BatchClassificationItem]`.
5. Handle partial failures: if LLM output is incomplete, log and process what was parsed.

Classification output per message (FR-27):
- `is_target_question: bool` — related to marketplace management
- `category: str` — same categories as FR-7
- `expertise_level: int` (1–5) — quality of discussion
- `commercial_potential: int` (1–5) — potential for business engagement

**Acceptance criteria:**
- Batches of 50–100 messages are processed in a single LLM call.
- Pre-filter reduces LLM costs by skipping short/non-question messages.
- Malformed LLM output is handled gracefully.
- Unit tests with mocked LLM responses.

---

## Task 7.3: Channel Metrics Computation

**File:** `src/mie/analyzer/metrics.py`

Implement `MetricsCalculator` class (FR-28):

```python
class MetricsCalculator:
    def compute(self, group_id: int, messages: list[Message], classifications: list[BatchClassificationItem]) -> ChannelScore:
        """Compute weighted channel score."""
```

### Metrics (FR-28)

| Metric | Description | Weight |
|--------|-------------|--------|
| Target Message Ratio | % of messages related to marketplace management | 0.30 |
| Question Density | Target questions per day | 0.25 |
| Engagement | Average replies per thread | 0.20 |
| Expert Activity | % of messages scored as expert-level (expertise >= 3) | 0.15 |
| Noise Level | % off-topic / spam messages | -0.10 |

**Channel Score** = weighted sum, normalized to 0–100.

### Output schema
```python
@dataclass
class ChannelScore:
    target_ratio: float          # 0.0–1.0
    avg_questions_per_day: float
    engagement_score: float
    expert_score: float
    noise_ratio: float
    final_score: float           # 0–100
    recommendation: str          # "active" / "monitor" / "skip"
```

### Recommendations (FR-29)
| Score Range | Recommendation |
|-------------|---------------|
| 70–100 | `active` (Actively participate) |
| 40–69 | `monitor` (Monitor) |
| 0–39 | `skip` (Not worth the time) |

Thresholds are configurable via config table.

**Acceptance criteria:**
- All five metrics are computed correctly.
- Weighted score is normalized to 0–100.
- Recommendation mapping is correct.
- Unit tests with synthetic data covering edge cases (empty channel, all spam, all relevant).

---

## Task 7.4: Channel Report Formatter

**File:** `src/mie/analyzer/report.py`

Implement `ReportFormatter` class (FR-30):

```python
class ReportFormatter:
    def format(self, group: Group, score: ChannelScore, message_count: int) -> str:
        """Format the analysis report for sending via Bot."""
```

Output format (FR-30):
```
Group: [title]
Analysis period: 30 days
Messages analyzed: [count]

Target messages: [X]%
Questions per day: [N]
Expert level: [score]/5
Noise level: [X]%

Channel Score: [score] / 100
Recommendation: [recommendation]
```

Also implement `send_report(group_id: int, report: str)`:
- Send the formatted report to the owner via Bot API (standalone `aiogram.Bot` instance).

**Acceptance criteria:**
- Report is formatted correctly with all metrics.
- Report is sent to the owner via Bot.
- Numbers are formatted readably (1 decimal place for percentages, integers where appropriate).

---

## Task 7.5: Channel Analysis Orchestrator

**File:** `src/mie/analyzer/` (called from Celery task)

Implement the full analysis flow as specified in architecture doc section 5.8:

```
analyze_channel(group_id)
    │
    ├─ Request history download (publish to Redis mie:backfill)
    │      ↓
    │   [Listener downloads, stores to DB, publishes mie:backfill_done]
    │      ↓
    ├─ Read stored messages from DB
    ├─ Batch classify (50–100 per batch) via cheap LLM
    ├─ Compute weighted metrics
    ├─ Persist to channel_stats table
    └─ Send report to owner via Bot API
```

Coordination:
1. The orchestrator (running on the worker) publishes a download request to Redis `mie:backfill`.
2. It then subscribes to `mie:backfill_done` and waits for the completion signal with a timeout (e.g., 15 minutes).
3. On completion, read the downloaded messages from DB.
4. Classify in batches using `BatchClassifier`.
5. Compute metrics using `MetricsCalculator`.
6. Persist results via `ChannelStatsRepository.create()`.
7. Format and send the report.

**Acceptance criteria:**
- Full analysis pipeline works end-to-end.
- Worker correctly coordinates with listener via Redis.
- Timeout is handled gracefully (report partial results or notify owner).
- Analysis does NOT block the listener or the bot.

---

## Task 7.6: Periodic Re-Analysis

**File:** handled in Phase 8 (Celery beat), but defined here for context

Per FR-31: the system shall re-compute channel metrics on a rolling weekly basis.

- Celery beat schedules `analyze_channel` for each active group every 7 days.
- Uses the latest 30-day window.
- Updated scores are stored in `channel_stats`.

This task will be implemented in Phase 8, but the analyzer module should support being called for re-analysis (idempotent — new rows in `channel_stats`, not updates).

---

## Task 7.7: Channel Analyzer Tests

**File:** `tests/unit/test_channel_analyzer.py`

Write tests for:

1. **BatchClassifier:** pre-filter logic, LLM response parsing, partial failures.
2. **MetricsCalculator:** various data distributions, edge cases (zero messages, all noise).
3. **ReportFormatter:** output format matches specification.
4. **Integration:** mock the full flow from messages to report.

**Acceptance criteria:**
- All tests pass.
- Edge cases covered.
- Mocks correctly simulate inter-container communication.
