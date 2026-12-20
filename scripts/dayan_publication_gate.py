#!/usr/bin/env python3
"""Permit delivery self-heal only after the completed run persisted a publication."""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path


STATE_PATH = Path(__file__).resolve().parent / "dayan_test_publisher" / "state.json"


def _parse_time(value: object):
    try:
        parsed = datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except (ValueError, TypeError, OverflowError):
        return None


def publication_happened_for_run(state: dict, run_started_at: object) -> bool:
    published = _parse_time(state.get("last_published_at"))
    started = _parse_time(run_started_at)
    return bool(published is not None and started is not None and published >= started)


def main() -> int:
    try:
        state = json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    eligible = isinstance(state, dict) and publication_happened_for_run(
        state, os.environ.get("DAYAN_WORKFLOW_RUN_STARTED_AT", "")
    )
    output = os.environ.get("GITHUB_OUTPUT", "")
    if output:
        with open(output, "a", encoding="utf-8") as file:
            file.write(f"eligible={'true' if eligible else 'false'}\n")
    print(
        "DAYAN_SELF_HEAL_GATE "
        + ("eligible=true" if eligible else "eligible=false")
        + "; only a persisted publication starts recovery."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
