# Phase 2 — LLM Integration: Bedrock Client, Prompts, Schemas

**Dependencies:** Phase 1 (settings, DB config repository)
**Estimated duration:** 2–3 days
**Modules:** `src/mie/llm/`

---

## Task 2.1: Pydantic Schemas for LLM I/O

**File:** `src/mie/llm/schemas.py`

Define Pydantic models for structured LLM communication:

### RelevanceResult (classification output)
```python
class RelevanceResult(BaseModel):
    relevance_score: float      # 0.0–1.0
    category: Literal[
        "conversion", "advertising", "product_card",
        "logistics", "penalties", "pricing", "other"
    ]
    is_question: bool
```

### DraftResult (generation output)
```python
class DraftResult(BaseModel):
    draft_answer: str           # The generated expert answer
    confidence_score: float     # 0.0–1.0
    risk_flag: str | None       # e.g., "legal_risk", "medical_claim", or None
```

### MessageContext (input for draft generation)
```python
class MessageContext(BaseModel):
    target_message: str
    thread_messages: list[str]      # up to 5 preceding messages
    group_title: str
    group_category: str | None
    rag_documents: list[str] | None # top-5 if RAG enabled
```

### BatchClassificationResult (for channel analysis)
```python
class BatchClassificationItem(BaseModel):
    message_index: int
    is_target_question: bool
    category: str
    expertise_level: int        # 1–5
    commercial_potential: int   # 1–5

class BatchClassificationResult(BaseModel):
    items: list[BatchClassificationItem]
```

**Acceptance criteria:**
- All schemas have proper validation (score ranges, enum values).
- Schemas are importable from `mie.llm.schemas`.

---

## Task 2.2: Prompt Templates

**File:** `src/mie/llm/prompts.py`

Implement prompt template management:

1. **System prompt** for draft generation — loaded from DB (`config` table, key `system_prompt`). Define a sensible default that will be used if no DB value exists:
   - Expert persona: experienced marketplace seller (Ozon, Wildberries).
   - Response rules per FR-14: 3–6 paragraphs, no advertising, no AI mentions, concrete actionable steps, expert-practitioner tone, Russian language.

2. **User prompt template** for draft generation — Jinja2 template that accepts `MessageContext` fields:
   - Question text
   - Thread context (preceding messages)
   - Group title/category
   - RAG documents (if provided)

3. **Relevance classification prompt** — system + user prompt for the lightweight classifier:
   - Input: message text + thread context
   - Expected output: JSON with `relevance_score`, `category`, `is_question`

4. **Batch classification prompt** — for channel analysis (FR-27):
   - Input: batch of 50–100 messages
   - Expected output: JSON array with classification for each message

5. Implement `PromptManager` class:
   - `get_system_prompt() -> str` — loads from DB config, falls back to default.
   - `render_user_prompt(context: MessageContext) -> str` — renders the Jinja2 template.
   - `render_relevance_prompt(message: str, thread: list[str]) -> tuple[str, str]` — returns (system, user) prompts.
   - `render_batch_classification_prompt(messages: list[str]) -> tuple[str, str]` — returns (system, user) prompts.

**Acceptance criteria:**
- All prompts are in Russian.
- System prompt is loadable from DB and changeable at runtime.
- Jinja2 templates render correctly with all optional fields.
- Unit tests verify template rendering with various inputs.

---

## Task 2.3: Bedrock Client Wrapper

**File:** `src/mie/llm/bedrock.py`

Implement `BedrockLLM` class as specified in architecture doc section 8.3:

```python
class BedrockLLM:
    def __init__(self, settings: Settings):
        self.client = boto3.client(
            "bedrock-runtime",
            region_name=settings.aws_region
        )
        self.model_id = settings.bedrock_model_id
        self.classifier_model_id = settings.bedrock_classifier_model_id

    async def invoke(
        self, system: str, user: str,
        model_id: str | None = None,
        max_tokens: int = 2048
    ) -> dict:
        ...
```

Requirements:
1. Use `asyncio.to_thread()` for the boto3 call to avoid blocking the event loop.
2. Parse the response body and return the content text.
3. Implement retry logic: 3 attempts, exponential backoff (1s, 2s, 4s) on transient errors (`ThrottlingException`, `ServiceUnavailableException`, `ModelTimeoutException`).
4. Implement circuit breaker pattern (architecture doc section 10.2):
   - 5 consecutive failures within 2 minutes → open circuit.
   - After 5 minutes → half-open (try one call).
   - On success → close circuit.
5. Two usage profiles:
   - `invoke_classifier(system, user)` — uses Haiku model, max_tokens=256.
   - `invoke_generator(system, user)` — uses Sonnet model, max_tokens=2048.
6. Parse JSON responses from LLM into Pydantic schemas (handle cases where LLM wraps JSON in markdown code blocks).

**Acceptance criteria:**
- Async calls don't block the event loop.
- Retries work with exponential backoff on transient errors.
- Circuit breaker opens after 5 failures and recovers.
- Both model profiles work correctly.
- Unit tests with mocked boto3 client cover success, retries, and circuit breaker states.

---

## Task 2.4: LLM Module Integration Tests

**File:** `tests/unit/test_llm.py`

Write tests for the LLM module:

1. Test `RelevanceResult` and `DraftResult` schema validation (valid/invalid inputs).
2. Test prompt rendering with various `MessageContext` combinations (with/without RAG, with/without thread).
3. Test `BedrockLLM` retry logic with mocked boto3 responses.
4. Test circuit breaker state transitions.
5. Test JSON parsing from LLM responses (clean JSON, markdown-wrapped JSON, malformed JSON).

**Acceptance criteria:**
- All tests pass.
- Mocks correctly simulate Bedrock API responses.
- Edge cases covered: empty thread, no RAG, malformed LLM output.
