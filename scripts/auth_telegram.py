#!/usr/bin/env python3
"""Bootstrap a Telethon session file interactively.

Run once before first ``docker compose up`` to authenticate the
Telegram user account.  The resulting ``.session`` file is stored
in the directory specified by ``TELEGRAM_SESSION_DIR`` (default: ``sessions/``).

Usage::

    python scripts/auth_telegram.py
    python scripts/auth_telegram.py --qr   # QR code login (no SMS/code needed)
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys

from dotenv import load_dotenv
from telethon import TelegramClient

logging.basicConfig(level=logging.DEBUG)
logging.getLogger("telethon").setLevel(logging.DEBUG)


async def qr_login(client: TelegramClient) -> None:
    """Authenticate via QR code — scan with Telegram on your phone."""
    from telethon.tl.functions.auth import (
        AcceptLoginTokenRequest,
        ExportLoginTokenRequest,
        ImportLoginTokenRequest,
    )
    from telethon.tl.types.auth import LoginToken, LoginTokenMigrateTo, LoginTokenSuccess

    api_id = int(os.environ["TELEGRAM_API_ID"])
    api_hash = os.environ["TELEGRAM_API_HASH"]

    while True:
        result = await client(
            ExportLoginTokenRequest(
                api_id=api_id,
                api_hash=api_hash,
                except_ids=[],
            )
        )

        if isinstance(result, LoginTokenSuccess):
            print("\n[OK] Authenticated via QR code!")
            return

        if isinstance(result, LoginTokenMigrateTo):
            # Need to reconnect to a different DC
            print(f"[DEBUG] Migrating to DC {result.dc_id}...")
            await client._switch_dc(result.dc_id)
            result = await client(ImportLoginTokenRequest(result.token))
            if isinstance(result, LoginTokenSuccess):
                print("\n[OK] Authenticated via QR code!")
                return

        if isinstance(result, LoginToken):
            import base64

            token_b64 = base64.urlsafe_b64encode(result.token).decode().rstrip("=")
            url = f"tg://login?token={token_b64}"

            print("\n" + "=" * 50)
            print("SCAN THIS QR CODE WITH TELEGRAM ON YOUR PHONE:")
            print("  Phone → Settings → Devices → Link Desktop Device")
            print("=" * 50)

            # Try to render QR in terminal
            try:
                import qrcode  # type: ignore[import-untyped]

                qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_L)
                qr.add_data(url)
                qr.print_ascii(invert=True)
            except ImportError:
                print(f"\n[QR URL]: {url}")
                print("(install 'qrcode' package for terminal QR display: uv pip install qrcode)")

            print(f"\n[DEBUG] Token expires: {result.expires}")
            print("Waiting for you to scan...")

            try:
                # Poll every 2 seconds for ~60 seconds
                for _ in range(30):
                    await asyncio.sleep(2)
                    try:
                        result2 = await client(ExportLoginTokenRequest(
                            api_id=api_id,
                            api_hash=api_hash,
                            except_ids=[],
                        ))
                        if isinstance(result2, LoginTokenSuccess):
                            print("\n[OK] Authenticated via QR code!")
                            return
                        if isinstance(result2, LoginTokenMigrateTo):
                            await client._switch_dc(result2.dc_id)
                            result3 = await client(ImportLoginTokenRequest(result2.token))
                            if isinstance(result3, LoginTokenSuccess):
                                print("\n[OK] Authenticated via QR code!")
                                return
                    except Exception as e:
                        err_name = type(e).__name__
                        if "PasswordRequired" in err_name or "password" in str(e).lower():
                            print("\n[DEBUG] QR scan accepted! 2FA password required.")
                            import getpass

                            from telethon.tl.functions.account import GetPasswordRequest
                            from telethon.tl.functions.auth import CheckPasswordRequest

                            password = getpass.getpass("Enter your 2FA password: ")
                            pwd_info = await client(GetPasswordRequest())

                            import hashlib

                            from telethon.password import compute_check

                            pwd_check = compute_check(pwd_info, password)
                            await client(CheckPasswordRequest(pwd_check))
                            print("\n[OK] Authenticated via QR + 2FA!")
                            return
                        print(f"[DEBUG] Poll error: {e}")
                        continue
            except asyncio.CancelledError:
                pass

            print("\n[WARN] QR token expired. Generating a new one...")


async def phone_login(client: TelegramClient) -> None:
    """Authenticate via phone number + code."""
    api_id = int(os.environ["TELEGRAM_API_ID"])
    api_hash = os.environ["TELEGRAM_API_HASH"]

    from telethon.tl.functions.auth import ResendCodeRequest, SendCodeRequest
    from telethon.tl.types import CodeSettings
    from telethon.tl.types.auth import SentCode

    phone = input("Enter phone number: ")
    result = await client(
        SendCodeRequest(phone, api_id, api_hash, settings=CodeSettings())
    )
    print(f"[DEBUG] SendCode result type: {type(result)}")
    if isinstance(result, SentCode):
        print(f"[DEBUG] Code delivery type: {type(result.type).__name__}")
        print(f"[DEBUG] Full sent_code: {result}")

    resend = input("Did you receive the code? (y/n): ").strip().lower()
    if resend == "n":
        print("[DEBUG] Requesting code resend (may switch to SMS)...")
        try:
            result2 = await client(ResendCodeRequest(phone, result.phone_code_hash))
            print(f"[DEBUG] Resend delivery type: {type(result2.type).__name__}")
            print(f"[DEBUG] Resend full: {result2}")
            phone_code_hash = result2.phone_code_hash
        except Exception as e:
            print(f"[WARN] Resend failed: {e}")
            print("Using original code hash, try entering the code anyway.")
            phone_code_hash = result.phone_code_hash
    else:
        phone_code_hash = result.phone_code_hash

    code = input("Enter the code: ")
    await client.sign_in(phone, code, phone_code_hash=phone_code_hash)


async def main() -> None:
    load_dotenv()

    api_id = int(os.environ["TELEGRAM_API_ID"])
    api_hash = os.environ["TELEGRAM_API_HASH"]
    session_name = os.environ.get("TELEGRAM_SESSION_NAME", "mie_session")
    session_dir = os.environ.get("TELEGRAM_SESSION_DIR", "sessions")

    print(f"[DEBUG] API ID: {api_id}")
    print(f"[DEBUG] API hash: {api_hash[:4]}...{api_hash[-4:]}")
    print(f"[DEBUG] Session path: {session_dir}/{session_name}")

    os.makedirs(session_dir, exist_ok=True)
    session_path = os.path.join(session_dir, session_name)

    client = TelegramClient(session_path, api_id, api_hash)

    print("[DEBUG] Connecting to Telegram...")
    await client.connect()
    print(f"[DEBUG] Connected: {client.is_connected()}")

    if await client.is_user_authorized():
        print("[DEBUG] Already authorized!")
    else:
        use_qr = "--qr" in sys.argv
        if not use_qr:
            choice = input("Auth method — (1) Phone+code  (2) QR code scan: ").strip()
            use_qr = choice == "2"

        if use_qr:
            await qr_login(client)
        else:
            await phone_login(client)

    me = await client.get_me()
    print(f"\nAuthenticated as {me.first_name} (ID: {me.id})")
    print(f"Session saved to {session_dir}/{session_name}.session")

    await client.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
