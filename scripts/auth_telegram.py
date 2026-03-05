#!/usr/bin/env python3
"""Bootstrap a Telethon session file interactively.

Run once before first ``docker compose up`` to authenticate the
Telegram user account.  The resulting ``.session`` file is stored
in the directory specified by ``TELEGRAM_SESSION_DIR`` (default: ``sessions/``).

Usage::

    python scripts/auth_telegram.py
"""

from __future__ import annotations

import asyncio
import os

from dotenv import load_dotenv
from telethon import TelegramClient


async def main() -> None:
    load_dotenv()

    api_id = int(os.environ["TELEGRAM_API_ID"])
    api_hash = os.environ["TELEGRAM_API_HASH"]
    session_name = os.environ.get("TELEGRAM_SESSION_NAME", "mie_session")
    session_dir = os.environ.get("TELEGRAM_SESSION_DIR", "sessions")

    os.makedirs(session_dir, exist_ok=True)
    session_path = os.path.join(session_dir, session_name)

    client = TelegramClient(session_path, api_id, api_hash)
    await client.start()

    me = await client.get_me()
    print(f"\nAuthenticated as {me.first_name} (ID: {me.id})")
    print(f"Session saved to {session_dir}/{session_name}.session")

    await client.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
