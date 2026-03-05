# E2E Smoke Test Checklist

Manual checklist to verify the full system after `docker compose up -d`.

## Prerequisites

- [ ] `.env` populated with real credentials (Telegram API, bot token, AWS, DB password)
- [ ] Telethon session bootstrapped via `python scripts/auth_telegram.py`
- [ ] `docker compose up -d` — all 8 services running

## Health

- [ ] `curl http://localhost:8099/health` returns `{"status": "healthy"}` (all checks `ok`)
- [ ] `curl http://localhost:8099/metrics` returns JSON with `active_groups >= 0`

## Listener

- [ ] Listener container logs show `Listener started, waiting for signals...`
- [ ] Redis key `mie:listener_heartbeat` exists (`redis-cli GET mie:listener_heartbeat`)

## Group Management (Bot)

- [ ] `/addgroup <chat_id>` adds a group and bot confirms
- [ ] `/listgroups` shows the added group as active
- [ ] `/removegroup <group_id>` deactivates the group

## Keyword Management (Bot)

- [ ] `/keywords add wildberries` adds keyword
- [ ] `/keywords` lists active keywords including `wildberries`
- [ ] `/keywords remove wildberries` removes the keyword

## Message Processing

- [ ] Post a message containing a keyword in a monitored group
- [ ] Worker logs show `process_message` task picked up
- [ ] Owner receives draft notification with Publish / Edit / Ignore buttons

## Approval Flow

- [ ] Click **Publish** → bot confirms, draft status becomes `queued`
- [ ] Click **Edit** on a new draft → bot prompts for edited text → submit → status `queued`
- [ ] Click **Ignore** → bot confirms, draft status becomes `ignored`
- [ ] Edit timeout: start edit, wait 30 min → draft reverts to `pending`

## Publishing

- [ ] Queued draft is published to the Telegram group within the configured delay window
- [ ] Draft status becomes `published`, `published_at` is set
- [ ] Rate limiting: second publish attempt within 10 min is delayed
- [ ] Quiet hours (23:00–07:00 MSK): publishes are held until morning

## Config (Bot)

- [ ] `/setthreshold relevance 0.7` updates the threshold
- [ ] `/config` shows all current configuration values with their active settings

## Channel Analysis (Bot)

- [ ] `/analyze <group_id>` triggers backfill + analysis
- [ ] Owner receives analysis report in Russian
