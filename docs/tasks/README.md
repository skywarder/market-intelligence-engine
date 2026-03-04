# Development Tasks — Market Intelligence Engine

## Phase Overview

| Phase | Module(s) | Dependencies | Est. Duration |
|-------|-----------|-------------|---------------|
| [Phase 1](phase-1-foundation.md) | `settings`, `db/` (models, engine, repositories), Alembic migrations | None | 2–3 days |
| [Phase 2](phase-2-llm-integration.md) | `llm/` (Bedrock client, prompts, schemas) | Phase 1 | 2–3 days |
| [Phase 3](phase-3-telegram-listener.md) | `listener/` (Telethon client, handlers) | Phase 1 | 2–3 days |
| [Phase 4](phase-4-message-processing.md) | `processing/` (filters, relevance, context, RAG, pipeline) | Phase 1, 2 | 2–3 days |
| [Phase 5](phase-5-approval-bot.md) | `bot/` (approval flow, admin commands) | Phase 1 | 3–4 days |
| [Phase 6](phase-6-publisher.md) | `publisher/` (rate limiter, queue, sender) | Phase 1, 3 | 2 days |
| [Phase 7](phase-7-channel-analyzer.md) | `analyzer/` (backfill, classifier, metrics, report) | Phase 1, 2 | 5–7 days |
| [Phase 8](phase-8-task-queue-api.md) | `tasks/` (Celery integration), `api/` (FastAPI health) | All above | 2–3 days |
| [Phase 9](phase-9-deployment.md) | Docker Compose, deployment, E2E testing | All above | 3–5 days |

**Total estimate: ~20–28 days**

## Key Reference Documents

- [SRS v2.0](../SRS-v1.md) — functional & non-functional requirements
- [Architecture Document](../architecture.md) — component design, data flows, ADRs

## Conventions

- **FR-N** — refers to Functional Requirement N in the SRS
- **ADR-N** — refers to Architecture Decision Record N in the architecture doc
- **Section X.Y** — refers to architecture doc section

## Dependency Graph

```
Phase 1 (Foundation)
  ├──► Phase 2 (LLM)
  │      ├──► Phase 4 (Processing) ◄── Phase 1
  │      └──► Phase 7 (Analyzer) ◄── Phase 1
  ├──► Phase 3 (Listener)
  │      └──► Phase 6 (Publisher) ◄── Phase 1
  ├──► Phase 5 (Bot)
  └──────────► Phase 8 (Tasks + API) ◄── All above
                 └──► Phase 9 (Deployment + E2E)
```
