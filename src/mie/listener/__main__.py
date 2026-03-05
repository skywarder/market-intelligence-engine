from __future__ import annotations

import asyncio
import logging
import signal

import redis.asyncio as aioredis

from mie.db.engine import get_engine
from mie.listener.client import ListenerClient
from mie.listener.handlers import register_handlers
from mie.listener.publisher import QueueDrainer
from mie.listener.pubsub import PubSubSubscriber
from mie.publisher import RateLimiter
from mie.settings import get_settings

logger = logging.getLogger(__name__)

HEARTBEAT_KEY = "mie:listener_heartbeat"
HEARTBEAT_TTL = 120
HEARTBEAT_INTERVAL = 60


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


async def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    settings = get_settings()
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

    logger.info("Listener started, waiting for signals...")

    # Wait for shutdown signal
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()

    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop_event.set)

    await stop_event.wait()
    logger.info("Shutdown signal received, stopping...")

    heartbeat_task.cancel()
    await drainer.stop()
    await pubsub.stop()
    await listener.stop()
    await engine.dispose()

    logger.info("Listener stopped.")


if __name__ == "__main__":
    asyncio.run(main())
