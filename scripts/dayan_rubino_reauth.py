#!/usr/bin/env python3
"""Complete a fresh Rubino login locally and verify the OfferChin profile.

This script never prints auth material, phone number, private key, or OTP.
It keeps the previous credentials untouched unless the full login succeeds.
"""
from __future__ import annotations

import asyncio
import getpass
import json
import os
from pathlib import Path
from typing import Any

import maxrubika

maxrubika.show_welcome_message = lambda *args, **kwargs: None

from maxrubika import Messenger, Rubino  # noqa: E402


CREDENTIALS = (
    Path.home() / ".config" / "dayan-rubino-auth" / "credentials.json"
)


def extract_profiles(payload: Any) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            for key, child in value.items():
                if key == "profiles" and isinstance(child, list):
                    found.extend(item for item in child if isinstance(item, dict))
                else:
                    walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)

    walk(payload)
    return found


def save_credentials(client: Messenger, phone: str) -> None:
    directory = CREDENTIALS.parent
    directory.mkdir(parents=True, exist_ok=True)
    os.chmod(directory, 0o700)

    payload = {
        "auth": client.auth,
        "private_key": client.private_key,
        "phone_number": phone,
        "user_guid": getattr(client, "guid", None),
        "platform": "rubino",
        "api_version": 6,
    }

    temporary = CREDENTIALS.with_suffix(".json.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    os.chmod(temporary, 0o600)
    os.replace(temporary, CREDENTIALS)
    os.chmod(CREDENTIALS, 0o600)


def safe_error_code(error: Exception) -> str:
    return str(
        getattr(error, "status_det", None)
        or getattr(error, "custom_status", None)
        or type(error).__name__
    )


async def main() -> int:
    client: Messenger | None = None
    stage = "INITIALIZE"

    try:
        phone = input("شماره موبایل با کد کشور: ").strip()
        if not phone:
            print("FAILED_STAGE=PHONE_INPUT")
            print("ERROR_CODE=EMPTY_PHONE")
            return 2

        client = Messenger(
            api_version=6,
            platform="rubino",
            login_mode="manual",
            as_dict=True,
            show_welcome=False,
            verify_ssl=True,
            continue_on_error=False,
            max_retries=2,
        )

        stage = "REQUEST_LOGIN_CODE"
        login_result = await client.request_login(phone)

        if login_result.status == "SendPassKey":
            password = getpass.getpass("رمز دومرحله‌ای حساب (در صورت درخواست): ")
            if not password:
                print("FAILED_STAGE=TWO_STEP_PASSWORD")
                print("ERROR_CODE=PASSWORD_REQUIRED")
                return 2
            login_result = await client.request_login(phone, password=password)

        if not login_result.phone_code_hash:
            print("FAILED_STAGE=REQUEST_LOGIN_CODE")
            print("ERROR_CODE=" + str(login_result.status or "NO_CODE_HASH"))
            return 2

        print("LOGIN_CODE_REQUESTED=true")
        otp = getpass.getpass("کد پیامک روبیکا (ورودی مخفی): ").strip()
        if not otp:
            print("FAILED_STAGE=VERIFY_LOGIN")
            print("ERROR_CODE=EMPTY_OTP")
            return 2

        stage = "VERIFY_LOGIN_AND_REGISTER_DEVICE"
        result = await client.verify_login(otp, login_result=login_result)

        if result is not client or not client.auth or not client.private_key:
            print("FAILED_STAGE=VERIFY_LOGIN_AND_REGISTER_DEVICE")
            print("ERROR_CODE=LOGIN_NOT_COMPLETED")
            return 2

        # Persist only after the library's complete login/registration flow succeeds.
        stage = "SAVE_LOCAL_CREDENTIALS"
        save_credentials(client, phone)
        print("DEVICE_REGISTRATION=COMPLETED")
        print("AUTH_SAVED_LOCALLY=true")

        stage = "VERIFY_RUBINO_PROFILE"
        async with Rubino(
            client=client,
            api_version=1,
            as_dict=True,
            verify_ssl=True,
            show_welcome=False,
            max_retries=2,
        ) as rubino:
            own = await rubino.get_me()
            own_ids = {
                str(profile.get("id") or profile.get("profile_id") or "").strip()
                for profile in extract_profiles(own)
            }
            own_ids.discard("")

            target = str(await rubino.get_profile_id("OfferChin") or "").strip()
            if not target or target not in own_ids:
                print("RUBINO_PROFILE_CHECK=NOT_OWNED_OR_NOT_FOUND")
                return 1

            await rubino.get_profile_info(target)
            print("RUBINO_PROFILE_CHECK=VERIFIED")
        return 0

    except Exception as error:
        print("FAILED_STAGE=" + stage)
        print("ERROR_CODE=" + safe_error_code(error))
        print("ERROR_TYPE=" + type(error).__name__)
        return 1

    finally:
        if client is not None:
            try:
                await client.close()
            except Exception:
                pass


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
