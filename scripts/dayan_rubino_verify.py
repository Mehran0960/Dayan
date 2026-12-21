#!/usr/bin/env python3
"""Read-only validation for Dayan's selected Rubino profile."""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from dayan_engine.destinations.rubino import RubinoDeliveryError, verify_rubino_profile  # noqa: E402


def main() -> int:
    auth = os.environ.get("RUBINO_AUTH", "").strip()
    profile_id = os.environ.get("RUBINO_PROFILE_ID", "").strip()
    username = os.environ.get("RUBINO_USERNAME", "").strip()
    if not auth:
        print("DAYAN_RUBINO_VERIFY_FAILED reason=RUBINO_AUTH_missing; no request sent.")
        return 2
    if not profile_id and not username:
        print("DAYAN_RUBINO_VERIFY_FAILED reason=RUBINO_USERNAME_or_PROFILE_ID_missing; no request sent.")
        return 2
    try:
        result = verify_rubino_profile(
            auth, profile_id or None, username=username or None, env=os.environ
        )
    except RubinoDeliveryError as exc:
        print(f"DAYAN_RUBINO_VERIFY_FAILED code={exc.code}; no post published.")
        return 1
    except Exception as exc:
        print(f"DAYAN_RUBINO_VERIFY_FAILED error_type={type(exc).__name__}; no post published.")
        return 1
    host = str(result.get("api_host") or "").strip()
    attempts = result.get("verification_attempts")
    detail = f" api_host={host}" if host else ""
    if attempts is not None:
        detail += f" attempts={attempts}"
    print(f"DAYAN_RUBINO_PROFILE_VERIFIED read_only=true{detail}; no profile identifiers logged.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
