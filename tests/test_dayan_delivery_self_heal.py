from __future__ import annotations

from datetime import datetime, timedelta, timezone

from scripts import dayan_delivery_self_heal as heal


def test_safe_retry_requires_confirmed_pre_submission_or_known_rubika_error():
    assert heal.safe_retry("rubika", {
        "status": "retry",
        "error_code": "rubika_video_upload_network_failure_before_publication",
    })
    assert heal.safe_retry("aparat", {
        "status": "retry",
        "submission_started": False,
    })
    assert not heal.safe_retry("aparat", {
        "status": "retry",
        "error_code": "HTTPError",
    })
    assert not heal.safe_retry("bale", {
        "status": "upload_result_unknown",
        "submission_started": True,
    })
    assert not heal.safe_retry("filo", {
        "status": "rejected_by_filo",
        "submission_started": True,
    })


def test_pending_credentials_become_retryable_only_when_configured(monkeypatch):
    monkeypatch.setattr(heal, "configured", lambda _destination: False)
    row = {"status": "pending_credentials", "attempt_started": False}
    assert not heal.safe_retry("eitaa", row)
    monkeypatch.setattr(heal, "configured", lambda _destination: True)
    assert heal.safe_retry("eitaa", row)
    assert not heal.safe_retry("eitaa", {
        "status": "pending_credentials",
        "attempt_started": True,
    })


def test_claim_selects_only_one_safe_retry_and_persists_lease(monkeypatch):
    now = datetime.now(timezone.utc)
    state = {
        "review_shorts": [{
            "source_message_id": 21729,
            "product_code": "51808",
            "destination_message_id": 17,
            "published_at": (now - timedelta(hours=2)).isoformat(),
        }],
        "external_delivery_ledger": {
            "21729:51808": {
                "destinations": {
                    "rubika": {
                        "status": "retry",
                        "error_code": "rubika_video_upload_network_failure_before_publication",
                    },
                    "bale": {
                        "status": "upload_result_unknown",
                        "submission_started": True,
                    },
                }
            }
        },
    }
    claim = heal.claim_one(state)
    assert state["delivery_repair_claim"]["status"] == "claimed"
    assert claim["destination"] == "rubika"
    assert claim["source_message_id"] == 21729
    assert claim["status"] == "claimed"


def test_find_review_uses_newest_qa_record_for_repeated_source_key():
    state = {
        "review_shorts": [
            {
                "source_message_id": 21731,
                "product_code": "49741",
                "destination_message_id": 10,
                "published_at": "2026-12-19T08:55:26+03:30",
            },
            {
                "source_message_id": 21731,
                "product_code": "49741",
                "destination_message_id": 16,
                "published_at": "2026-12-20T07:32:35+03:30",
            },
        ]
    }
    selected = heal.find_review(state, "21731:49741")
    assert selected is not None
    assert selected["destination_message_id"] == 16


def test_claim_uses_latest_qa_message_for_repeated_source_key():
    now = datetime.now(timezone.utc)
    state = {
        "review_shorts": [
            {
                "source_message_id": 21731,
                "product_code": "49741",
                "destination_message_id": 10,
                "published_at": (now - timedelta(hours=20)).isoformat(),
            },
            {
                "source_message_id": 21731,
                "product_code": "49741",
                "destination_message_id": 16,
                "published_at": (now - timedelta(hours=1)).isoformat(),
            },
        ],
        "external_delivery_ledger": {
            "21731:49741": {
                "destinations": {
                    "rubika": {
                        "status": "retry",
                        "error_code": "rubika_video_upload_network_failure_before_publication",
                        "submission_started": False,
                    }
                }
            }
        },
    }
    claim = heal.claim_one(state)
    assert claim is not None
    assert claim["qa_message_id"] == 16
