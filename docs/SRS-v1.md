# SOFTWARE REQUIREMENTS SPECIFICATION

## Project: Market Intelligence Engine (AI Community Assistant)

| Field | Value |
|---|---|
| Version | 2.0 |
| Client | AI Seller |
| Type | Internal Growth Tool |
| Language | Russian (default), extensible architecture |
| Date | 2026-03-04 |

---

# 1. System Purpose

The system monitors selected Telegram groups (via user account), identifies relevant marketplace seller questions, generates expert-quality draft answers via LLM, and publishes them after manual approval by the owner.

Additionally, the system evaluates new groups via retrospective analysis to help the owner prioritize where to invest time.

## 1.1 Core Objectives

1. Listen to configured Telegram groups in real time.
2. Identify relevant questions about marketplace operations (Ozon, Wildberries).
3. Generate expert-quality draft answers via LLM.
4. Send drafts to the owner for approval via Telegram Bot.
5. Publish approved answers on behalf of the user account.
6. Evaluate group quality when new groups are added (30-day backfill analysis).

## 1.2 Out of Scope (MVP)

- Automatic publishing without human approval.
- Post-publish engagement tracking (reactions, replies, DMs).
- Sentiment analysis of reactions.
- Opinion leader detection.
- Weekly pain reports.
- Multi-account support.
- Web dashboard.

---

# 2. System Architecture

## 2.1 Components

| # | Component | Responsibility |
|---|---|---|
| 1 | Telegram Listener (Telethon) | Real-time message ingestion from groups |
| 2 | Message Processing Engine | Filtering, classification, anti-spam |
| 3 | Relevance & Scoring Module | LLM-based relevance scoring and categorization |
| 4 | Context Builder | Thread context extraction, optional RAG |
| 5 | LLM Integration (Amazon Bedrock) | Draft answer generation |
| 6 | Approval Bot (Telegram Bot API) | Owner notification, approval flow, admin commands |
| 7 | Publishing Module | Answer delivery via Telethon |
| 8 | Channel Analyzer | Retrospective group quality analysis |
| 9 | Database (PostgreSQL) | Persistent storage |
| 10 | Task Queue (Celery + Redis) | Async processing, scheduling |

## 2.2 High-Level Data Flow

```
Telegram Group Message
    → Listener (Telethon)
    → Anti-Spam Filter
    → Relevance Classifier (lightweight LLM)
    → Context Builder (thread + optional RAG)
    → Draft Generator (Claude Sonnet via Bedrock)
    → Approval Bot → Owner
    → [Publish / Edit / Ignore]
    → Publishing Module (Telethon) + Logging
```

## 2.3 Telegram Integration Model

The system uses **two separate Telegram integrations**:

| Integration | Technology | Purpose |
|---|---|---|
| User Account | Telethon (MTProto) | Listening to groups, publishing answers |
| Bot Account | Telegram Bot API | Approval flow, admin commands, notifications |

**MVP uses a single user account.** The owner must NOT use their primary personal Telegram account — a dedicated account is required.

---

# 3. Functional Requirements

---

## 3.1 Telegram Listener

### FR-1: Connection

The system shall connect to Telegram via a dedicated user account using Telethon (MTProto protocol).

### FR-2: Group Monitoring

The system shall monitor new messages in all groups marked as `is_active = true` in the database.

### FR-3: Message Ingestion

For each incoming message, the system shall store:

| Field | Description |
|---|---|
| `chat_id` | Telegram group ID |
| `message_id` | Telegram message ID |
| `user_id` | Author's Telegram user ID |
| `username` | Author's username (if available) |
| `text` | Message text or media caption |
| `reply_to_message_id` | Parent message ID (if reply) |
| `has_media` | Boolean flag |
| `created_at` | Message timestamp |

### FR-4: Media Handling

- Messages with media **and** a text caption: process the caption text.
- Messages with media but **no** text: skip (do not process).
- Voice messages, stickers, animations: skip.

### FR-5: Thread Context

The system shall retrieve up to 5 preceding messages in the same thread (reply chain) when processing a target message, to provide conversational context.

---

## 3.2 Message Filtering

### FR-6: Keyword Filter

The system shall support a configurable list of keywords. Messages matching at least one keyword proceed to relevance scoring. Keywords are managed via admin bot commands.

### FR-7: Relevance AI Filter

The system shall make a lightweight LLM request to classify each keyword-matched message.

**Input:** message text + thread context.

**Output:**

| Field | Type | Description |
|---|---|---|
| `relevance_score` | float 0.0–1.0 | How relevant the message is |
| `category` | enum | One of: conversion, advertising, product_card, logistics, penalties, pricing, other |
| `is_question` | boolean | Whether the message is a question seeking help |

Messages with `relevance_score < threshold` (configurable, default: 0.5) or `is_question = false` are skipped.

### FR-8: Anti-Spam Rules

The system shall NOT generate a draft if any of the following conditions are met. **All thresholds are configurable via admin commands** with the following defaults:

| Rule | Default | Configurable |
|---|---|---|
| Thread already has more than N replies | N = 10 | Yes |
| Message is older than T hours | T = 2 | Yes |
| Message text is shorter than L characters | L = 20 | Yes |
| Author is in the blacklist | — | Yes (manage blacklist) |
| Daily publish limit for this group is reached | 5 per group | Yes |

---

## 3.3 Context Builder

### FR-9: Thread Context Assembly

The system shall assemble a context block containing:

- The target message text.
- Up to 5 preceding messages in the thread (per FR-5).
- Group title and category (if configured).

### FR-10: RAG Layer (Optional)

When enabled, the system shall:

- Query a vector store (pgvector) with the message text.
- Retrieve top-5 relevant knowledge documents.
- Append them to the LLM prompt as reference context.

RAG can be enabled/disabled per group via admin commands.

---

## 3.4 LLM Integration

### FR-11: Provider

The system shall integrate with Amazon Bedrock via `boto3`. Supported model: Claude Sonnet 4.x.

### FR-12: Prompt Structure

The system shall use:

- A **system prompt** (configurable, stored in DB): defines the expert persona and response rules.
- A **user prompt template** (dynamic): includes the question, thread context, and optional RAG context.

### FR-13: LLM Output

The LLM shall return:

| Field | Type | Description |
|---|---|---|
| `draft_answer` | string | The generated expert answer |
| `confidence_score` | float 0.0–1.0 | Model's confidence in the answer quality |
| `risk_flag` | string or null | E.g., "legal_risk", "medical_claim", null |

### FR-14: Draft Content Rules

The generated answer shall:

- Be 3–6 paragraphs.
- Not contain advertising for AI Seller or any service.
- Not mention AI, ChatGPT, or any LLM.
- Contain concrete, actionable steps.
- Use the tone of an experienced practitioner (expert-practitioner).
- Be written in Russian.

---

## 3.5 Approval Flow

### FR-15: Draft Notification

The system shall send each draft to the owner via the Telegram Bot with the following format:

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

### FR-16: Publish Action

When the owner taps **Publish**:

1. The system applies the random delay (FR-22).
2. The system sends the answer to the group via Telethon (as a reply to the original message).
3. The draft status is set to `published`.
4. The published text and timestamp are recorded.

### FR-17: Edit Action

When the owner taps **Edit**:

1. The bot prompts: "Send the corrected text."
2. The bot waits for the owner's response.
3. **Timeout: 30 minutes.** If no response is received:
   - The draft reverts to `pending` status.
   - The bot notifies the owner: "Edit timed out. Draft returned to pending."
4. If the owner sends corrected text, it replaces the draft and the system proceeds as with Publish.

### FR-18: Ignore Action

The draft status is set to `ignored`. No further action.

---

## 3.6 Rate Limiting & Anti-Ban

### FR-19: Per-Group Daily Limit

Maximum publications per group per day: **configurable, default 5**.

When the limit is reached, new drafts for that group are queued until the next day (00:00 server time).

### FR-20: Minimum Interval Between Publications

The system shall enforce a minimum interval of **10 minutes** between any two publications (across all groups).

### FR-21: Publication Cooldown Window

The system shall NOT publish messages between **23:00 and 07:00** server time (configurable). Messages approved during this window are queued for 07:00.

### FR-22: Random Delay

Each publication shall be delayed by a random interval of **30–120 seconds** after approval, to simulate human behavior.

### FR-23: Telegram Restriction Handling

If the Telegram user account receives a restriction or ban:

1. The system shall **immediately alert** the owner via the Bot.
2. All pending publications shall be **queued** (not discarded).
3. The listener shall attempt automatic reconnection with exponential backoff.
4. When the restriction lifts, queued publications resume (subject to rate limits).

---

## 3.7 Channel Quality Analysis (Backfill)

### FR-24: Automatic Analysis on Group Add

When a new group is added to the system:

- The analysis shall start **automatically by default**.
- Admin can disable auto-analysis globally via bot command.
- Admin can manually trigger analysis for any group via `/analyze <group>`.

### FR-25: History Download

The system shall download messages from the last **30 days** or up to **10,000 messages** (whichever limit is reached first) using:

```python
client.iter_messages(chat, offset_date=now - timedelta(days=30))
```

Rate limits must be respected (throttle requests, handle `FloodWaitError`).

### FR-26: Batch Processing

Downloaded messages shall be processed in batches of **50–100 messages**. Processing runs asynchronously and shall NOT block the main listener.

### FR-27: Message Classification

For each message, a lightweight classifier determines:

| Field | Type | Description |
|---|---|---|
| `is_target_question` | boolean | Related to marketplace management |
| `category` | enum | Same categories as FR-7 |
| `expertise_level` | int 1–5 | Quality of discussion |
| `commercial_potential` | int 1–5 | Potential for business engagement |

**Cost optimization:** Use a cheap classifier (Bedrock lightweight model or open-source) for initial pass. Only messages > 150 characters and identified as questions go through deeper analysis.

### FR-28: Channel Metrics

The system shall compute the following metrics per group:

| Metric | Description | Weight |
|---|---|---|
| Target Message Ratio | % of messages related to marketplace management | 0.30 |
| Question Density | Target questions per day | 0.25 |
| Engagement | Average replies per thread | 0.20 |
| Expert Activity | % of messages scored as expert-level (3+) | 0.15 |
| Noise Level | % off-topic / spam messages | -0.10 |

**Channel Score** = weighted sum, normalized to 0–100.

### FR-29: Recommendations

Based on the channel score:

| Score Range | Recommendation |
|---|---|
| 70–100 | Actively participate |
| 40–69 | Monitor |
| 0–39 | Not worth the time |

Thresholds are configurable.

### FR-30: Channel Report

After analysis, the owner receives a report via Bot:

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

### FR-31: Periodic Re-Analysis

The system shall re-compute channel metrics on a **rolling weekly basis** using the latest 30-day window. Updated scores are stored in `channel_stats`.

---

## 3.8 Admin Interface (Telegram Bot Commands)

### FR-32: Group Management

| Command | Action |
|---|---|
| `/addgroup <chat_id or invite_link>` | Add a group to monitoring |
| `/removegroup <chat_id>` | Deactivate a group |
| `/listgroups` | Show all active groups with scores |

### FR-33: Configuration

| Command | Action |
|---|---|
| `/keywords` | Show current keyword list |
| `/keywords add <word>` | Add keyword |
| `/keywords remove <word>` | Remove keyword |
| `/blacklist add <user_id>` | Block a user |
| `/blacklist remove <user_id>` | Unblock a user |
| `/setlimit <group_id> <N>` | Set daily publish limit for group |
| `/setthreshold <param> <value>` | Adjust anti-spam thresholds |
| `/rag on/off [group_id]` | Toggle RAG globally or per group |
| `/analyze <group_id>` | Trigger manual channel analysis |
| `/autoanalyze on/off` | Toggle auto-analysis on group add |
| `/status` | System health: listener status, queue size, today's stats |

### FR-34: Queue Management

| Command | Action |
|---|---|
| `/queue` | Show pending publications |
| `/queue flush` | Publish all queued drafts (respecting rate limits) |
| `/queue clear` | Discard all queued drafts |

---

## 3.9 Logging

### FR-35: Activity Log

The system shall persistently log for each processed message:

- Original question text.
- Generated draft text.
- Published text (if different from draft).
- Whether it was edited by the owner.
- Approval action (publish / edit / ignore).
- Timestamps for each stage.
- LLM confidence score and risk flag.

---

# 4. Non-Functional Requirements

---

## 4.1 Performance

| Metric | Target |
|---|---|
| Message processing latency (ingestion → draft ready) | ≤ 10 seconds |
| LLM response latency | ≤ 5 seconds |
| Channel backfill analysis (10,000 messages) | ≤ 10 minutes |
| Backfill analysis shall not block the main listener | Required |

## 4.2 Reliability

- The listener shall auto-restart on crash (process supervisor).
- LLM calls shall retry on transient Bedrock errors (max 3 retries, exponential backoff).
- Task queue (Celery) shall persist tasks to Redis — no task loss on worker restart.
- Database connections shall use connection pooling.

## 4.3 Security

| Concern | Requirement |
|---|---|
| Telegram session | Stored encrypted at rest |
| AWS credentials | Stored in environment variables, never in code or config files |
| Server access | SSH key only, no password auth |
| Bot token | Stored in environment variables |
| Admin commands | Restricted to owner's Telegram user ID |

## 4.4 Scalability

| Parameter | MVP Target |
|---|---|
| Telegram groups | ≥ 50 |
| Messages per day (ingestion) | ≥ 10,000 |
| Publications per day | Up to 5 per group |

## 4.5 Localization

- All LLM prompts and generated answers: Russian.
- Admin bot interface: Russian.
- Architecture shall allow adding new languages by extending prompt templates and classifier categories without code changes.

---

# 5. Technical Architecture

## 5.1 Technology Stack

| Layer | Technology |
|---|---|
| Language | Python 3.11+ |
| Web Framework | FastAPI (health checks, optional API) |
| Telegram (user) | Telethon |
| Telegram (bot) | aiogram or python-telegram-bot |
| LLM | Amazon Bedrock (Claude Sonnet 4.x) via boto3 |
| Database | PostgreSQL 15+ |
| Vector Store | pgvector (for RAG, optional) |
| Cache / Broker | Redis |
| Task Queue | Celery |
| Containerization | Docker + Docker Compose |

## 5.2 Database Schema

### Table: `groups`

| Column | Type | Description |
|---|---|---|
| `id` | SERIAL PK | Internal ID |
| `telegram_chat_id` | BIGINT UNIQUE NOT NULL | Telegram group ID |
| `title` | VARCHAR(255) | Group display name |
| `is_active` | BOOLEAN DEFAULT true | Whether monitoring is enabled |
| `rag_enabled` | BOOLEAN DEFAULT false | Whether RAG is active for this group |
| `daily_publish_limit` | INT DEFAULT 5 | Max publications per day |
| `created_at` | TIMESTAMPTZ | When added |
| `updated_at` | TIMESTAMPTZ | Last modified |

### Table: `messages`

| Column | Type | Description |
|---|---|---|
| `id` | SERIAL PK | Internal ID |
| `group_id` | INT FK → groups.id | Group reference |
| `telegram_message_id` | BIGINT NOT NULL | Telegram message ID |
| `user_id` | BIGINT | Author's Telegram user ID |
| `username` | VARCHAR(255) | Author's username |
| `text` | TEXT | Message text or caption |
| `reply_to_message_id` | BIGINT | Parent message ID |
| `has_media` | BOOLEAN DEFAULT false | Whether the message has media |
| `relevance_score` | FLOAT | 0.0–1.0, null if not scored |
| `category` | VARCHAR(50) | Classification category |
| `is_question` | BOOLEAN | Whether classified as a question |
| `status` | VARCHAR(20) DEFAULT 'new' | new / filtered / draft / published / ignored |
| `created_at` | TIMESTAMPTZ | Message timestamp |
| `processed_at` | TIMESTAMPTZ | When the system processed it |

**Indexes:** `(group_id, status)`, `(group_id, created_at)`, `(telegram_message_id, group_id) UNIQUE`

### Table: `drafts`

| Column | Type | Description |
|---|---|---|
| `id` | SERIAL PK | Internal ID |
| `message_id` | INT FK → messages.id UNIQUE | Source message |
| `generated_text` | TEXT NOT NULL | LLM-generated draft |
| `edited_text` | TEXT | Owner's edited version (null if not edited) |
| `published_text` | TEXT | Final published text |
| `confidence_score` | FLOAT | LLM confidence 0.0–1.0 |
| `risk_flag` | VARCHAR(50) | Risk type or null |
| `approval_action` | VARCHAR(20) | publish / edit / ignore |
| `approved_at` | TIMESTAMPTZ | When owner acted |
| `published_at` | TIMESTAMPTZ | When actually published |
| `created_at` | TIMESTAMPTZ | When draft was generated |

### Table: `channel_stats`

| Column | Type | Description |
|---|---|---|
| `id` | SERIAL PK | Internal ID |
| `group_id` | INT FK → groups.id | Group reference |
| `period_start` | DATE NOT NULL | Analysis window start |
| `period_end` | DATE NOT NULL | Analysis window end |
| `total_messages` | INT | Messages analyzed |
| `target_ratio` | FLOAT | % target messages |
| `avg_questions_per_day` | FLOAT | Question density |
| `engagement_score` | FLOAT | Average thread replies |
| `expert_score` | FLOAT | Expert activity score |
| `noise_ratio` | FLOAT | % off-topic |
| `final_score` | FLOAT | Composite 0–100 |
| `recommendation` | VARCHAR(50) | active / monitor / skip |
| `created_at` | TIMESTAMPTZ | When computed |

**Indexes:** `(group_id, period_end)`, `(group_id, created_at)`

### Table: `keywords`

| Column | Type | Description |
|---|---|---|
| `id` | SERIAL PK | Internal ID |
| `word` | VARCHAR(100) UNIQUE NOT NULL | Keyword or phrase |
| `is_active` | BOOLEAN DEFAULT true | Whether active |
| `created_at` | TIMESTAMPTZ | When added |

### Table: `blacklist`

| Column | Type | Description |
|---|---|---|
| `id` | SERIAL PK | Internal ID |
| `telegram_user_id` | BIGINT UNIQUE NOT NULL | Blocked user |
| `reason` | VARCHAR(255) | Why blocked |
| `created_at` | TIMESTAMPTZ | When added |

### Table: `config`

| Column | Type | Description |
|---|---|---|
| `key` | VARCHAR(100) PK | Config parameter name |
| `value` | TEXT NOT NULL | Parameter value (JSON-encoded) |
| `updated_at` | TIMESTAMPTZ | Last modified |

Used for: anti-spam thresholds, quiet hours, global settings.

---

# 6. Constraints

1. The system shall NEVER publish automatically without owner approval.
2. The system shall enforce a minimum 10-minute interval between any two publications.
3. The system shall NOT use the owner's primary personal Telegram account.
4. The system shall NOT generate answers for messages in the blacklist.
5. The system shall NOT publish during quiet hours (default: 23:00–07:00 server time).

---

# 7. Success Metrics

| Metric | Target |
|---|---|
| Draft approval rate (published / total drafts) | ≥ 60% |
| Telegram account bans | ≤ 1 per year |
| Inbound DMs generated per month | ≥ 5 |
| System uptime | ≥ 99% (excluding planned maintenance) |

---

# 8. Risks

| Risk | Impact | Mitigation |
|---|---|---|
| Telegram account ban | System stops publishing | Rate limiting (FR-19–22), random delays, quiet hours, dedicated account |
| LLM generates incorrect/harmful advice | Reputation damage | Human approval (FR-15–18), risk_flag (FR-13), confidence threshold |
| High LLM costs from backfill analysis | Budget overrun | Cheap classifier first pass (FR-27), batch processing |
| Telegram API rate limits during backfill | Slow analysis, FloodWait | Throttling, sleep, FloodWaitError handling (FR-25) |
| Large groups with restricted history | Incomplete analysis | Graceful degradation — analyze what's available |

---

# Appendix A: Future Extensions (Not in MVP)

The following features are explicitly excluded from MVP but represent the strategic roadmap:

## A.1 Post-Publish Engagement Tracking

- Track reactions, replies, and DMs generated by published answers.
- Measure per-answer effectiveness.
- Feed back into LLM prompt optimization.

## A.2 Pain Map & Market Intelligence

- Identify top recurring problems across groups.
- Track complaint frequency by category.
- Generate weekly pain reports.
- Use insights to inform AI Seller product roadmap.

## A.3 Opinion Leader Detection

- Identify influential users in groups.
- Score users by expertise and engagement.
- Prioritize answering questions from high-influence users.

## A.4 AI Seller Integration

### Scenario A — Pain Intelligence → Product Roadmap

When the system detects recurring pain points across multiple groups (e.g., "48 mentions of problem X across 17 groups in 2 weeks"), it can automatically create feature requests in AI Seller's backlog and prioritize the roadmap based on real market demand.

### Scenario B — Proactive Copilot

When the system detects widespread issues (e.g., "conversion drops after ranking algorithm update"), AI Seller can proactively notify its clients and suggest audits.

### Scenario C — Competitive Intelligence

Track discussions about competitor tools, trending services, and market shifts to inform strategic decisions.

## A.5 Community Radar (Monetizable Feature)

A feature within AI Seller showing:

- Top 5 problems of the week across 50+ seller groups.
- New penalties and rule changes.
- Advertising trends.
- Pain alerts (e.g., "27 sellers complaining about CPC increase in last 3 days").

## A.6 Multi-Account Support

Pool of Telegram user accounts distributed across groups for resilience and higher throughput.

## A.7 Web Dashboard

Admin web interface with analytics, approval history, group performance charts, and configuration management.

---

# Appendix B: MVP Development Estimate

| Module | Estimate |
|---|---|
| Telegram Listener + Message Ingestion | 2–3 days |
| Message Filtering & Relevance Scoring | 2–3 days |
| LLM Integration & Draft Generation | 2–3 days |
| Approval Bot + Admin Commands | 3–4 days |
| Publishing Module + Rate Limiting | 2 days |
| Channel Quality Analysis (Backfill) | 5–7 days |
| Database, Docker, Infrastructure | 2–3 days |
| Testing & Stabilization | 3–5 days |
| **Total** | **~20–28 days** |
