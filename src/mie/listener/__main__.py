from __future__ import annotations

import asyncio
import datetime
import logging
import signal

import redis.asyncio as aioredis

from mie.db.engine import get_engine
from mie.listener.client import ListenerClient
from mie.listener.handlers import register_handlers
from mie.listener.publisher import QueueDrainer
from mie.listener.pubsub import PubSubSubscriber
from mie.logging import setup_logging
from mie.outbox.events import SessionStatus
from mie.publisher import RateLimiter
from mie.settings import get_settings

logger = logging.getLogger(__name__)

HEARTBEAT_KEY = "mie:listener_heartbeat"
HEARTBEAT_TTL = 120
HEARTBEAT_INTERVAL = 60
LEADGEN_HEARTBEAT_INTERVAL = 300


async def _heartbeat_loop(redis_url: str) -> None:
    r = aioredis.from_url(redis_url)
    try:
        while True:
            await r.set(HEARTBEAT_KEY, "1", ex=HEARTBEAT_TTL)
            await asyncio.sleep(HEARTBEAT_INTERVAL)
    except asyncio.CancelledError:
        pass
    finally:
        await r.close()


async def _session_status(listener: ListenerClient) -> SessionStatus:
    try:
        connected = listener.client.is_connected()
        if connected and not await listener.client.is_user_authorized():
            return "unauthorized"
        flood_until = listener.flood_wait_until
        if flood_until is not None and flood_until > datetime.datetime.now(datetime.UTC):
            return "flood_wait"
        return "ok" if connected else "error"
    except Exception:
        logger.exception("Failed to determine session status")
        return "error"


async def _leadgen_heartbeat_loop(listener: ListenerClient) -> None:
    while True:
        await listener.report_health(await _session_status(listener))
        await asyncio.sleep(LEADGEN_HEARTBEAT_INTERVAL)


async def main() -> None:
    settings = get_settings()
    setup_logging("listener", json_output=settings.log_json)
    engine = get_engine()
    listener = ListenerClient(settings)
    rate_limiter = RateLimiter(settings)

    await listener.start()
    register_handlers(listener)

    pubsub = PubSubSubscriber(listener, settings, rate_limiter)
    await pubsub.start()

    drainer = QueueDrainer(listener, settings, rate_limiter)
    await drainer.start()

    heartbeat_task = asyncio.create_task(_heartbeat_loop(settings.redis_url))
    leadgen_heartbeat_task = asyncio.create_task(_leadgen_heartbeat_loop(listener))

    logger.info("Listener started, waiting for signals...")

    # Wait for shutdown signal OR unexpected Telethon disconnect
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()

    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop_event.set)

    stop_task = asyncio.create_task(stop_event.wait())
    # client.disconnected is a Future (not a coroutine); pass it directly to asyncio.wait
    disconnect_future = listener.client.disconnected
    done, pending = await asyncio.wait(
        [stop_task, disconnect_future], return_when=asyncio.FIRST_COMPLETED
    )
    for t in pending:
        t.cancel()

    clean_shutdown = stop_task in done
    if not clean_shutdown:
        exc = disconnect_future.exception() if disconnect_future.done() and not disconnect_future.cancelled() else None
        logger.error("Telethon disconnected unexpectedly: %s — restarting container", exc)

    logger.info("Shutdown signal received, stopping..." if clean_shutdown else "Stopping after disconnect...")

    heartbeat_task.cancel()
    leadgen_heartbeat_task.cancel()
    await drainer.stop()
    await pubsub.stop()
    await listener.stop()
    await engine.dispose()

    logger.info("Listener stopped.")
    if not clean_shutdown:
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
