"""Delivery of the transactional outbox to LeadGen (signed, retried)."""

from __future__ import annotations

import datetime
import hashlib
import hmac
import json
import logging
import time
from dataclasses import dataclass

import httpx
import redis.asyncio as aioredis
from aiogram import Bot

from mie.db.engine import get_session
from mie.db.models import OutboundEvent
from mie.db.repositories.outbound_events import OutboundEventRepository
from mie.settings import Settings, get_settings
from mie.tasks import celery_app, run_async

logger = logging.getLogger(__name__)

_SCHEMA_VERSION = 1
_HTTP_TIMEOUT = 10.0
# Stop starting new requests after this, so results are committed well before the
# run_async timeout (120s) would cancel the task and roll the whole batch back.
_RUN_BUDGET_SECONDS = 60.0
_BACKOFF_BASE_SECONDS = 15
_BACKOFF_MAX_SECONDS = 3600
_SENT_RETENTION = datetime.timedelta(days=7)
_RETRYABLE_CLIENT_ERRORS = frozenset({408, 429})
_ALERT_KEY = "mie:leadgen_alert"
_ALERT_THROTTLE_SECONDS = 3600


def sign(secret: str, timestamp: str, body: bytes) -> str:
    mac = hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256)
    return "sha256=" + mac.hexdigest()


def backoff_delay(attempts: int) -> datetime.timedelta:
    """Delay before the next attempt, given the number of attempts made before this one."""
    seconds = min(_BACKOFF_BASE_SECONDS * 2 ** min(attempts, 20), _BACKOFF_MAX_SECONDS)
    return datetime.timedelta(seconds=seconds)


def build_body(event: OutboundEvent) -> bytes:
    envelope = {
        "event_id": str(event.event_id),
        "event_type": event.event_type,
        "schema_version": _SCHEMA_VERSION,
        "occurred_at": event.occurred_at.isoformat(),
        "payload": event.payload,
    }
    return json.dumps(envelope, separators=(",", ":"), ensure_ascii=False).encode()


@celery_app.task  # type: ignore[untyped-decorator]
def deliver_outbound_events() -> None:
    run_async(_deliver_outbound_events())


async def _deliver_outbound_events(transport: httpx.AsyncBaseTransport | None = None) -> None:
    settings = get_settings()
    if not settings.leadgen_events_url:
        return

    rejected: list[str] = []
    async with httpx.AsyncClient(timeout=_HTTP_TIMEOUT, transport=transport) as client:
        await _deliver_batch(client, settings, rejected)

    async with get_session() as session:
        await OutboundEventRepository(session).purge_sent(
            datetime.datetime.now(datetime.UTC) - _SENT_RETENTION
        )

    if rejected:
        await _alert_rejected(settings, rejected)


async def _deliver_batch(
    client: httpx.AsyncClient, settings: Settings, rejected: list[str]
) -> None:
    """Deliver due events one transaction at a time.

    Claiming a single row per transaction keeps its ``SKIP LOCKED`` row lock until its outcome
    is committed, so a concurrent run cannot send it too, and unclaimed rows stay unlocked.
    Each outcome is durable even if a later event fails or the task is cancelled.
    """
    deadline = time.monotonic() + _RUN_BUDGET_SECONDS
    last_id = 0  # never re-claim a row within one run, even if its backoff has elapsed
    for _ in range(settings.leadgen_events_batch_size):
        if time.monotonic() >= deadline:
            return
        async with get_session() as session:
            repo = OutboundEventRepository(session)
            due = await repo.claim_due(limit=1, after_id=last_id)
            if not due:
                return
            event = due[0]
            last_id = event.id
            outcome = await _deliver_one(client, repo, settings, event)
        if outcome.rejected_status is not None:
            rejected.append(f"{event.event_type} {event.event_id}: HTTP {outcome.rejected_status}")
        if outcome.unreachable:
            return  # leave the rest pending: do not tie up the solo worker on an outage


@dataclass(frozen=True)
class _Outcome:
    rejected_status: int | None = None  # status code of a permanent 4xx
    unreachable: bool = False  # transport-level failure (timeout, network)


async def _deliver_one(
    client: httpx.AsyncClient,
    repo: OutboundEventRepository,
    settings: Settings,
    event: OutboundEvent,
) -> _Outcome:
    """Send one event and record the outcome."""
    body = build_body(event)
    timestamp = str(int(time.time()))
    headers = {
        "Content-Type": "application/json",
        "X-MIE-Timestamp": timestamp,
        "X-MIE-Signature": sign(settings.leadgen_events_secret, timestamp, body),
    }
    unreachable = False
    try:
        response = await client.post(settings.leadgen_events_url, content=body, headers=headers)
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        error = f"{type(exc).__name__}: {exc}"
        unreachable = isinstance(exc, httpx.TransportError)
    else:
        if response.is_success:
            await repo.mark_sent(event.id)
            return _Outcome()
        error = f"HTTP {response.status_code}: {response.text[:500]}"
        if response.is_client_error and response.status_code not in _RETRYABLE_CLIENT_ERRORS:
            logger.error("Event %s rejected by LeadGen: %s", event.event_id, error)
            await repo.mark_dead(event.id, error)
            return _Outcome(rejected_status=response.status_code)

    if event.attempts + 1 >= settings.leadgen_events_max_attempts:
        logger.error("Event %s gave up after retries: %s", event.event_id, error)
        await repo.mark_dead(event.id, error)
    else:
        logger.warning("Event %s delivery failed, will retry: %s", event.event_id, error)
        await repo.mark_retry(
            event.id,
            error,
            datetime.datetime.now(datetime.UTC) + backoff_delay(event.attempts),
        )
    return _Outcome(unreachable=unreachable)


async def _acquire_alert_slot(settings: Settings) -> bool:
    """At most one rejection alert per hour. Alerts anyway if Redis is unavailable."""
    try:
        r = aioredis.from_url(settings.redis_url)  # type: ignore[no-untyped-call]
        try:
            return bool(await r.set(_ALERT_KEY, "1", nx=True, ex=_ALERT_THROTTLE_SECONDS))
        finally:
            await r.close()
    except Exception:
        logger.exception("Failed to check the alert throttle")
        return True


async def _alert_rejected(settings: Settings, rejected: list[str]) -> None:
    if not await _acquire_alert_slot(settings):
        return
    hint = ""
    if any(line.endswith("HTTP 401") for line in rejected):
        hint = "\nHTTP 401: check LEADGEN_EVENTS_SECRET and the server clocks, then requeue."
    text = (
        f"LeadGen rejected {len(rejected)} event(s), marked dead:\n"
        + "\n".join(rejected[:5])
        + hint
    )
    bot = Bot(token=settings.bot_token)
    try:
        await bot.send_message(settings.owner_telegram_id, text)
    except Exception:
        logger.exception("Failed to alert owner about rejected events")
    finally:
        await bot.session.close()
