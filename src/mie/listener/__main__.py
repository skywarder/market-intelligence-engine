from __future__ import annotations

import asyncio
import logging
import signal

from mie.db.engine import get_engine
from mie.listener.client import ListenerClient
from mie.listener.handlers import register_handlers
from mie.listener.publisher import QueueDrainer, RateLimiterPlaceholder
from mie.listener.pubsub import PubSubSubscriber
from mie.settings import get_settings

logger = logging.getLogger(__name__)


async def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    settings = get_settings()
    engine = get_engine()
    listener = ListenerClient(settings)
    rate_limiter = RateLimiterPlaceholder()

    await listener.start()
    register_handlers(listener)

    pubsub = PubSubSubscriber(listener, settings, rate_limiter)
    await pubsub.start()

    drainer = QueueDrainer(listener, settings, rate_limiter)
    await drainer.start()

    logger.info("Listener started, waiting for signals...")

    # Wait for shutdown signal
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()

    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop_event.set)

    await stop_event.wait()
    logger.info("Shutdown signal received, stopping...")

    await drainer.stop()
    await pubsub.stop()
    await listener.stop()
    await engine.dispose()

    logger.info("Listener stopped.")


if __name__ == "__main__":
    asyncio.run(main())
