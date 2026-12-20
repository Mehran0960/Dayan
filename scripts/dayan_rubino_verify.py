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
    if not auth:
        print("DAYAN_RUBINO_VERIFY_FAILED reason=RUBINO_AUTH_missing; no request sent.")
        return 2
    if not profile_id:
        print("DAYAN_RUBINO_VERIFY_FAILED reason=RUBINO_PROFILE_ID_missing; no request sent.")
        return 2
    try:
        result = verify_rubino_profile(auth, profile_id, env=os.environ)
    except RubinoDeliveryError as exc:
        print(f"DAYAN_RUBINO_VERIFY_FAILED code={exc.code}; no post published.")
        return 1
    except Exception as exc:
        print(f"DAYAN_RUBINO_VERIFY_FAILED error_type={type(exc).__name__}; no post published.")
        return 1
    print(
        "DAYAN_RUBINO_PROFILE_VERIFIED "
        f"profile_id={result['profile_id']} "
        f"display_name={result.get('display_name') or 'not_returned'}; read_only=true."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
