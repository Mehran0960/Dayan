from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from dayan_test_publisher import relay
import dayan_short_pipeline as pipeline


def test_publication_cycle_target_is_47_minutes() -> None:
    assert relay.MIN_PUBLISH_INTERVAL_MINUTES == 47
    assert relay.MAX_PUBLISH_INTERVAL_MINUTES == 47
    assert relay.DEFAULT_PUBLISH_INTERVAL_MINUTES == 47
    assert relay.choose_next_publish_interval_minutes() == 47


def test_sms_and_price_lookup_budgets_are_wider_but_bounded() -> None:
    assert pipeline.SMS_ORDER_MAX_LOOKUPS_PER_RUN == 72
    assert relay.MAX_PRICE_CHECK_CANDIDATES_PER_RUN == 96
    assert pipeline.SMS_BANNER_REQUEST_TIMEOUT == (5, 12)
    assert pipeline.SMS_BANNER_REQUEST_MAX_ATTEMPTS == 2


def test_product_price_lookup_backoff_is_product_scoped_and_expires() -> None:
    from datetime import datetime, timedelta, timezone

    current = datetime(2026, 12, 24, 8, 0, tzinfo=timezone.utc)
    state = {}
    retry_at = relay.record_price_lookup_failure(
        state, "47324", "live_price_missing", now=current
    )
    assert retry_at == current + timedelta(minutes=30)
    assert relay.active_price_lookup_backoff_codes(state, now=current) == {"47324"}
    assert relay.active_price_lookup_backoff_codes(
        state, now=current + timedelta(minutes=31)
    ) == set()
