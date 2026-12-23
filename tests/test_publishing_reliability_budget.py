from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from dayan_test_publisher import relay
import dayan_short_pipeline as pipeline


def test_publication_cycle_target_is_57_minutes() -> None:
    assert relay.MIN_PUBLISH_INTERVAL_MINUTES == 57
    assert relay.MAX_PUBLISH_INTERVAL_MINUTES == 57
    assert relay.DEFAULT_PUBLISH_INTERVAL_MINUTES == 57
    assert relay.choose_next_publish_interval_minutes() == 57


def test_sms_lookup_budget_is_wider_but_bounded() -> None:
    assert pipeline.SMS_ORDER_MAX_LOOKUPS_PER_RUN == 48
    assert pipeline.SMS_BANNER_REQUEST_TIMEOUT == (5, 12)
    assert pipeline.SMS_BANNER_REQUEST_MAX_ATTEMPTS == 2
