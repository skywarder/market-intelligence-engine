# Phase 4 — Message Processing Pipeline

**Dependencies:** Phase 1 (DB repositories), Phase 2 (LLM integration)
**Estimated duration:** 2–3 days
**Modules:** `src/mie/processing/`

---

## Task 4.1: Keyword Filter

**File:** `src/mie/processing/filters.py`

Implement `KeywordFilter` class:

```python
class KeywordFilter:
    def __init__(self, keyword_repo: KeywordRepository):
        self._keywords: set[str] = set()
        self._last_refresh: float = 0

    async def refresh(self) -> None:
        """Reload keywords from DB. Called periodically or on demand."""

    def matches(self, text: str) -> bool:
        """Check if text contains any active keyword. Case-insensitive."""
```

Requirements (FR-6):
1. Load active keywords from DB via `KeywordRepository.get_active()`.
2. Cache keywords in memory, refresh every 60 seconds.
3. Match is case-insensitive.
4. Match substrings (keyword "ozon" matches "проблема с Ozon").
5. Support multi-word keywords (phrase matching).

**Acceptance criteria:**
- Keywords loaded from DB and cached.
- Case-insensitive matching works for Russian and English text.
- Multi-word phrases match correctly.
- Unit tests cover: single keyword match, no match, multi-word match, case variations.

---

## Task 4.2: Anti-Spam Rules

**File:** `src/mie/processing/filters.py`

Implement `AntiSpamFilter` class:

```python
class AntiSpamFilter:
    async def is_blocked(self, message: Message) -> bool:
        """Return True if the message should be blocked."""
```

Rules per FR-8 (all thresholds loaded from `config` table via `ConfigRepository`):

| Rule | Check | Default |
|------|-------|---------|
| Too many replies | `message_repo.get_replies_count() > max_thread_replies` | 10 |
| Too old | `now - message.created_at > max_message_age_hours` | 2 hours |
| Too short | `len(message.text) < min_message_length` | 20 chars |
| Blacklisted author | `blacklist_repo.is_blocked(message.user_id)` | — |
| Daily limit reached | `draft_repo.count_published_today(group_id) >= group.daily_publish_limit` | 5 per group |

**Acceptance criteria:**
- All five rules are checked.
- Thresholds are loaded from DB config (not hardcoded).
- Returns `True` if ANY rule matches.
- Unit tests for each rule independently and combined.

---

## Task 4.3: Relevance Scorer

**File:** `src/mie/processing/relevance.py`

Implement `RelevanceScorer` class as specified in architecture doc section 5.3:

```python
class RelevanceScorer:
    def __init__(self, llm: BedrockLLM, prompt_manager: PromptManager, config_repo: ConfigRepository):
        ...

    async def score(self, message_text: str, thread_messages: list[str]) -> RelevanceResult:
        """Classify a message using the lightweight LLM (Haiku)."""
```

Requirements (FR-7):
1. Build the relevance prompt using `PromptManager.render_relevance_prompt()`.
2. Call `BedrockLLM.invoke_classifier()` (Haiku model).
3. Parse response into `RelevanceResult` schema.
4. Add a convenience property `is_relevant` that checks:
   - `relevance_score >= threshold` (from config, default 0.5)
   - `is_question == True`

**Acceptance criteria:**
- Uses the Haiku model (cheap/fast).
- Correctly parses structured JSON output.
- Handles malformed LLM output gracefully (log error, return a "not relevant" result).
- Unit tests with mocked LLM responses.

---

## Task 4.4: Thread Context Assembly

**File:** `src/mie/processing/context.py`

Implement `ContextBuilder` class as specified in architecture doc section 5.4:

```python
class ContextBuilder:
    async def build(
        self,
        message: Message,
        thread_messages: list[Message],
    ) -> MessageContext:
        """Assemble full context for draft generation."""
```

Steps:
1. Accept pre-fetched thread messages (already retrieved earlier in the pipeline).
2. Fetch group metadata (title, category) from `GroupRepository`.
3. If RAG is enabled for this group (`group.rag_enabled`), query pgvector for top-5 relevant documents.
4. Format into `MessageContext` schema.

**RAG sub-module** (`src/mie/processing/rag.py`):
```python
class RAGRetriever:
    async def search(self, query: str, limit: int = 5) -> list[str]:
        """Query pgvector for relevant knowledge documents."""
```

Note: RAG is optional (FR-10). Implement the interface and a basic pgvector query. The `knowledge_documents` table schema is in architecture doc section 7.5.

**Acceptance criteria:**
- Context is correctly assembled with all components.
- RAG is only queried when enabled for the group.
- Works correctly with empty thread (no preceding messages).
- Unit tests with mocked dependencies.

---

## Task 4.5: Processing Pipeline Orchestrator

**File:** `src/mie/processing/pipeline.py`

Implement the full pipeline as specified in architecture doc section 5.2:

```python
async def process_message(message_id: int) -> None:
    """Full processing pipeline for a single message."""
```

Pipeline steps (in order):
1. Load message from DB.
2. **Keyword filter** — if no match, set status `filtered`, return.
3. **Anti-spam rules** — if blocked, set status `filtered`, return.
4. **Thread context** — fetch up to 5 preceding messages via `message_repo.get_thread()`.
5. **Relevance scoring** (LLM call) — if not relevant, set status `filtered`, return.
6. **Full context builder** — group metadata + optional RAG.
7. **Draft generation** (LLM call) — generate expert answer.
8. **Save draft** to DB, set message status to `draft`.
9. **Notify owner** via Bot API — send the draft notification.

Refer to architecture doc section 5.2 for the detailed flow diagram and rationale for step ordering.

**Owner notification** (step 9):
- Use a standalone `aiogram.Bot` instance (not the Dispatcher — that runs in the bot container).
- Format the notification per FR-15:
  ```
  Group: [group title]
  Link: [link to original message]

  Original question:
  [message text]

  Draft answer:
  [generated text]

  Confidence: [score] | Risk: [flag or "none"]

  [Publish] [Edit] [Ignore]
  ```
- Inline keyboard with three buttons. Callback data encodes the draft ID.

**Acceptance criteria:**
- Pipeline executes steps in the correct order.
- Each filter/scoring step correctly short-circuits on failure.
- Message status is updated at each stage.
- Draft is saved with all fields (generated_text, confidence_score, risk_flag).
- Owner receives a properly formatted notification with inline keyboard.
- Unit tests with mocked LLM and DB.
- Integration test covering the full pipeline with mock LLM.

---

## Task 4.6: Processing Module Tests

**Files:** `tests/unit/test_filters.py`, `tests/unit/test_relevance.py`, `tests/unit/test_context_builder.py`

Write comprehensive unit tests:

### test_filters.py
- Keyword filter: match, no match, case-insensitive, multi-word, empty keywords list.
- Anti-spam: each rule independently, combined rules, threshold from config.

### test_relevance.py
- Successful classification with valid LLM response.
- Handling of malformed LLM output.
- Threshold comparison with various scores.

### test_context_builder.py
- Context with thread messages.
- Context without thread (standalone message).
- Context with RAG enabled/disabled.
- Context with missing group metadata.

**Acceptance criteria:**
- All tests pass.
- Edge cases are covered.
- Mocks correctly isolate each component.
