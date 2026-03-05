from __future__ import annotations

import asyncio

from mie.bot.app import create_bot, create_dispatcher
from mie.logging import setup_logging
from mie.settings import get_settings


def main() -> None:
    settings = get_settings()
    setup_logging("bot", json_output=settings.log_json)
    bot = create_bot(settings)
    dp = create_dispatcher(settings)
    asyncio.run(dp.start_polling(bot))


if __name__ == "__main__":
    main()
