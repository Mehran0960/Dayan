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


def test_rubino_pending_credentials_require_explicit_enablement(monkeypatch):
    monkeypatch.delenv("RUBINO_ENABLE_PUBLISHING", raising=False)
    monkeypatch.setenv("RUBINO_AUTH", "auth-test")
    monkeypatch.setenv("RUBINO_PROFILE_ID", "profile-test")
    assert not heal.configured("rubino")

    monkeypatch.setenv("RUBINO_ENABLE_PUBLISHING", "true")
    assert heal.configured("rubino")

    monkeypatch.delenv("RUBINO_PROFILE_ID", raising=False)
    monkeypatch.setenv("RUBINO_USERNAME", "OfferChin")
    assert heal.configured("rubino")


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





def test_rubino_retry_requires_transient_pre_submission_failure():
    assert heal.safe_retry("rubino", {
        "status": "retry",
        "submission_started": False,
        "error_code": "rubino_asset_upload_networkerror_ConnectTimeoutError",
    })
    assert heal.safe_retry("rubino", {
        "status": "retry",
        "submission_started": False,
        "error_code": "rubino_asset_upload_http_503",
    })
    assert not heal.safe_retry("rubino", {
        "status": "retry",
        "submission_started": False,
        "error_code": "rubino_asset_upload_http_403",
    })
    assert not heal.safe_retry("rubino", {
        "status": "retry",
        "submission_started": True,
        "error_code": "rubino_add_post_TimeoutError",
    })
    # Rows skipped before credentials existed must never become public retries.
    assert not heal.safe_retry("rubino", {
        "status": "pending_credentials",
        "attempt_started": False,
    })


def test_rubino_candidate_waits_for_route_and_is_scoped_to_approved_test(monkeypatch):
    current = datetime.now(timezone.utc)
    monkeypatch.setenv("RUBINO_ENABLE_PUBLISHING", "true")
    monkeypatch.setenv("RUBINO_AUTH", "auth-test")
    monkeypatch.setenv("RUBINO_USERNAME", "OfferChin")
    monkeypatch.setenv("DAYAN_RUBINO_RECOVERY_TARGET_KEY", "20967:41442")
    monkeypatch.setenv("DAYAN_RUBINO_UPLOAD_ROUTE_AVAILABLE", "false")
    state = {
        "review_shorts": [
            {
                "source_message_id": 20967,
                "product_code": "41442",
                "destination_message_id": 63,
                "published_at": (current - timedelta(hours=1)).isoformat(),
            },
            {
                "source_message_id": 19982,
                "product_code": "48527",
                "destination_message_id": 62,
                "published_at": (current - timedelta(hours=2)).isoformat(),
            },
        ],
        "external_delivery_ledger": {
            "20967:41442": {"destinations": {"rubino": {
                "status": "retry",
                "submission_started": False,
                "error_code": "rubino_api_v1_preflight_hosts_exhausted_networkerror_Connect",
            }}},
            "19982:48527": {"destinations": {"rubino": {
                "status": "retry",
                "submission_started": False,
                "error_code": "rubino_api_v1_preflight_hosts_exhausted_networkerror_Connect",
            }}},
        },
    }

    assert heal.candidates(state) == []

    monkeypatch.setenv("DAYAN_RUBINO_UPLOAD_ROUTE_AVAILABLE", "true")
    candidates = heal.candidates(state)
    assert len(candidates) == 1
    assert candidates[0]["key"] == "20967:41442"
    assert candidates[0]["destination"] == "rubino"



def test_candidate_destination_filter_limits_recovery_to_rubino(monkeypatch):
    current = datetime.now(timezone.utc)
    monkeypatch.setenv("RUBINO_ENABLE_PUBLISHING", "true")
    monkeypatch.setenv("RUBINO_AUTH", "auth-test")
    monkeypatch.setenv("RUBINO_USERNAME", "OfferChin")
    monkeypatch.setenv("DAYAN_RUBINO_RECOVERY_TARGET_KEY", "20967:41442")
    monkeypatch.setenv("DAYAN_RUBINO_UPLOAD_ROUTE_AVAILABLE", "true")
    monkeypatch.setenv("DAYAN_SELF_HEAL_DESTINATION_FILTER", "rubino")
    state = {
        "review_shorts": [{
            "source_message_id": 20967,
            "product_code": "41442",
            "destination_message_id": 63,
            "published_at": (current - timedelta(hours=1)).isoformat(),
        }],
        "external_delivery_ledger": {
            "20967:41442": {
                "destinations": {
                    "rubino": {
                        "status": "retry",
                        "submission_started": False,
                        "error_code": "rubino_asset_upload_ConnectionTimeoutError",
                    },
                    "aparat": {
                        "status": "retry",
                        "submission_started": False,
                        "error_code": "aparat_connection_timeout",
                    },
                }
            }
        },
    }

    candidates = heal.candidates(state)
    assert len(candidates) == 1
    assert candidates[0]["destination"] == "rubino"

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

def test_watchdog_dispatches_after_one_missed_five_minute_publisher_poll(monkeypatch, capsys):
    import json
    import urllib.request

    fixed_now = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(heal, "now", lambda: fixed_now)
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")

    requests = []

    class FakeResponse:
        def __init__(self, status, body):
            self.status = status
            self.body = body

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self):
            return self.body

    def fake_urlopen(request, timeout=20):
        requests.append((request.get_method(), request.full_url, timeout))
        if request.get_method() == "GET":
            payload = {
                "workflow_runs": [{
                    "status": "completed",
                    "created_at": (fixed_now - timedelta(minutes=7)).isoformat(),
                }]
            }
            return FakeResponse(200, json.dumps(payload).encode("utf-8"))
        return FakeResponse(204, b"")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    heal.run_watchdog({
        "last_published_at": (fixed_now - timedelta(minutes=60)).isoformat(),
        "next_publish_interval_minutes": 40,
    })

    assert [item[0] for item in requests] == ["GET", "POST"]
    assert requests[1][1].endswith("/actions/workflows/dayan-auto-publish.yml/dispatches")
    assert "DAYAN_WATCHDOG_DISPATCH_ACCEPTED" in capsys.readouterr().out




def test_watchdog_dispatches_early_by_previous_successful_cycle_duration(monkeypatch, capsys):
    import json
    import urllib.request

    fixed_now = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(heal, "now", lambda: fixed_now)
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")

    requests = []

    class FakeResponse:
        def __init__(self, status, body):
            self.status = status
            self.body = body

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self):
            return self.body

    def fake_urlopen(request, timeout=20):
        requests.append((request.get_method(), request.full_url, timeout))
        if request.get_method() == "GET":
            payload = {"workflow_runs": [{
                "status": "completed",
                "created_at": (fixed_now - timedelta(minutes=8)).isoformat(),
            }]}
            return FakeResponse(200, json.dumps(payload).encode("utf-8"))
        return FakeResponse(204, b"")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    heal.run_watchdog({
        "last_published_at": (fixed_now - timedelta(minutes=32)).isoformat(),
        "next_publish_interval_minutes": 40,
        "last_publish_duration_seconds": 900,
    })
    assert [item[0] for item in requests] == ["GET", "POST"]
    assert requests[1][1].endswith("/actions/workflows/dayan-auto-publish.yml/dispatches")
    assert "DAYAN_WATCHDOG_DISPATCH_ACCEPTED" in capsys.readouterr().out


def test_filo_login_guard_blocks_repeated_account_logins_and_retries():
    now = datetime.now(timezone.utc)
    state = {
        "filo_account_login_attempted_at": (now - timedelta(minutes=5)).isoformat(),
        "filo_login_backoff_until": (now + timedelta(minutes=55)).isoformat(),
        "review_shorts": [{
            "source_message_id": 21731,
            "product_code": "49741",
            "destination_message_id": 16,
            "published_at": (now - timedelta(hours=1)).isoformat(),
        }],
        "external_delivery_ledger": {
            "21731:49741": {
                "destinations": {
                    "filo": {
                        "status": "retry",
                        "error_code": "filo_login_api_rejected",
                        "submission_started": False,
                    }
                }
            }
        },
    }

    assert heal.filo_login_backoff_active(state, now)
    assert heal.filo_account_login_guard_active(state, now)
    assert heal.candidates(state) == []


def test_verify_existing_batches_multiple_filo_records_into_one_login(monkeypatch):
    now = datetime.now(timezone.utc)
    reviews = []
    ledger = {}
    for i, code in enumerate(("49741", "51808", "48502"), start=1):
        key = f"{21730 + i}:{code}"
        reviews.append({
            "source_message_id": 21730 + i,
            "product_code": code,
            "destination_message_id": 100 + i,
            "published_at": (now - timedelta(hours=2)).isoformat(),
        })
        ledger[key] = {
            "destinations": {
                "filo": {
                    "status": "submitted_pending_approval",
                    "url": f"https://ifilo.net/v/test{i}",
                    "visibility": "pending_review",
                }
            }
        }
    state = {
        "review_shorts": reviews,
        "external_delivery_ledger": ledger,
    }
    observed = []

    monkeypatch.setattr(
        heal,
        "qa_context",
        lambda review: (None, None, f"عنوان محصول {review['product_code']}", None),
    )
    def batch(expectations, *, env=None):
        observed.append((expectations, env))
        return [
            {
                "status": "submitted_pending_approval",
                "found": True,
                "public_url": item["expected_url"],
                "visibility": "pending_review",
                "checked_at": now.isoformat(),
                "account_listing_checked": True,
            }
            for item in expectations
        ]
    monkeypatch.setattr(heal, "verify_existing_filo_videos", batch)

    checked = heal.verify_existing(state)

    assert checked == 3
    assert len(observed) == 1
    assert len(observed[0][0]) == 3
    assert state["filo_account_login_attempted_at"]
    assert state["filo_account_login_last_success_at"]
    assert not state.get("filo_login_backoff_until")


def test_verify_existing_skips_filo_during_account_login_backoff(monkeypatch):
    now = datetime.now(timezone.utc)
    state = {
        "filo_login_backoff_until": (now + timedelta(minutes=20)).isoformat(),
        "review_shorts": [{
            "source_message_id": 21731,
            "product_code": "49741",
            "destination_message_id": 16,
            "published_at": (now - timedelta(hours=1)).isoformat(),
        }],
        "external_delivery_ledger": {
            "21731:49741": {
                "destinations": {
                    "filo": {
                        "status": "submitted_pending_approval",
                        "url": "https://ifilo.net/v/test",
                    }
                }
            }
        },
    }
    calls = []
    monkeypatch.setattr(heal, "verify_existing_filo_videos", lambda *args, **kwargs: calls.append(args))
    assert heal.verify_existing(state) == 0
    assert calls == []

def test_self_heal_workflow_runs_only_after_a_verified_publication():
    from pathlib import Path

    workflow = Path(".github/workflows/dayan-delivery-self-heal.yml").read_text(
        encoding="utf-8"
    )
    trigger_block = workflow.split("\\npermissions:", 1)[0]
    assert "workflow_run:" in trigger_block
    assert "Dayan Short Quality Review Publisher" in trigger_block
    assert "Dayan Rubino One-time Public Test" in trigger_block
    assert "schedule:" not in trigger_block
    assert "workflow_dispatch:" not in trigger_block
    assert "\\n  push:" not in trigger_block
    assert "needs.publication-gate.outputs.eligible == 'true'" in workflow
    assert "github.event.workflow_run.event == 'schedule'" in workflow
    assert "github.event.workflow_run.event == 'workflow_dispatch'" in workflow
    assert "github.event.workflow_run.event == 'push'" in workflow
    assert workflow.count("continue-on-error: true") >= 3
    assert "DAYAN_SCHEDULE_REPAIR" in workflow
    assert "DAYAN_ONE_SHOT_REVIEW_" in workflow
    assert "DAYAN_ONE_SHOT_PRODUCT:" in workflow
    assert "DAYAN_RUBIKA_TEST:" in workflow
    assert "DAYAN_RUBINO_NETWORK_PROBE_URL" in workflow
    assert 'RUBINO_ENABLE_PUBLISHING: "true"' in workflow
    assert "DAYAN_RUBINO_RECOVERY_TARGET_KEY" not in workflow
    assert "DAYAN_SELF_HEAL_DESTINATION_FILTER" not in workflow
    claim_step = workflow.split("Claim safe retries for all destinations", 1)[1].split(
        "Persist repair claim before any upload", 1
    )[0]
    for credential_name in (
        "APARAT_COOKIE_HEADER:",
        "FILO_USER:",
        "YOUTUBE_CLIENT_ID:",
        "OFFERCHIN_TELEGRAM_BOT_TOKEN:",
        "BALE_BOT_TOKEN:",
        "RUBIKA_BOT_TOKEN:",
        "EITAA_BOT_TOKEN:",
        "RUBINO_AUTH:",
    ):
        assert credential_name in claim_step
    arm_step = workflow.split("Arm claimed delivery", 1)[1].split(
        "Persist send boundary before provider request", 1
    )[0]
    for credential_name in (
        "APARAT_COOKIE_HEADER:",
        "FILO_USER:",
        "FILO_PASS:",
        "YOUTUBE_CLIENT_ID:",
        "OFFERCHIN_TELEGRAM_BOT_TOKEN:",
        "BALE_BOT_TOKEN:",
        "RUBIKA_BOT_TOKEN:",
        "EITAA_BOT_TOKEN:",
        "RUBINO_AUTH:",
    ):
        assert credential_name in arm_step
    assert "publication-gate:" in workflow



def test_watchdog_cancels_only_an_in_progress_run_stale_beyond_70_minutes(monkeypatch, capsys):
    import json
    import urllib.request

    fixed_now = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(heal, "now", lambda: fixed_now)
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    requests = []

    class FakeResponse:
        def __init__(self, status, body=b""):
            self.status, self.body = status, body
        def __enter__(self):
            return self
        def __exit__(self, *_args):
            return False
        def read(self):
            return self.body

    old = (fixed_now - timedelta(minutes=75)).isoformat()

    def fake_urlopen(request, timeout=20):
        requests.append((request.get_method(), request.full_url, timeout))
        if request.get_method() == "GET":
            payload = {"workflow_runs":[{
                "id": 12345, "status": "in_progress",
                "created_at": old, "run_started_at": old,
            }]}
            return FakeResponse(200, json.dumps(payload).encode())
        return FakeResponse(202)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    heal.run_watchdog({
        "last_published_at": (fixed_now - timedelta(minutes=90)).isoformat(),
        "next_publish_interval_minutes": 40,
    })
    assert [item[0] for item in requests] == ["GET", "POST"]
    assert requests[1][1].endswith("/actions/runs/12345/cancel")
    output = capsys.readouterr().out
    assert "DAYAN_WATCHDOG_STALE_CANCEL_REQUESTED" in output
    assert "threshold_minutes=70" in output


def test_watchdog_cancels_the_legacy_publisher_after_35_minutes_even_before_cadence(monkeypatch, capsys):
    import json
    import urllib.request

    fixed_now = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(heal, "now", lambda: fixed_now)
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    requests = []

    class FakeResponse:
        def __init__(self, status, body=b""):
            self.status, self.body = status, body
        def __enter__(self):
            return self
        def __exit__(self, *_args):
            return False
        def read(self):
            return self.body

    old = (fixed_now - timedelta(minutes=36)).isoformat()

    def fake_urlopen(request, timeout=20):
        requests.append((request.get_method(), request.full_url, timeout))
        if request.get_method() == "GET":
            payload = {"workflow_runs":[{
                "id": 51731191587, "status": "in_progress",
                "created_at": old, "run_started_at": old,
            }]}
            return FakeResponse(200, json.dumps(payload).encode())
        return FakeResponse(202)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    heal.run_watchdog({
        "last_published_at": (fixed_now - timedelta(minutes=10)).isoformat(),
        "next_publish_interval_minutes": 40,
    })
    assert [item[0] for item in requests] == ["GET", "POST"]
    assert requests[1][1].endswith("/actions/runs/51731191587/cancel")
    output = capsys.readouterr().out
    assert "DAYAN_WATCHDOG_STALE_CANCEL_REQUESTED" in output
    assert "threshold_minutes=35" in output


def test_watchdog_does_not_cancel_the_legacy_publisher_before_35_minutes(monkeypatch, capsys):
    import json
    import urllib.request

    fixed_now = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(heal, "now", lambda: fixed_now)
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    requests = []

    class FakeResponse:
        def __init__(self, status, body=b""):
            self.status, self.body = status, body
        def __enter__(self):
            return self
        def __exit__(self, *_args):
            return False
        def read(self):
            return self.body

    old = (fixed_now - timedelta(minutes=34)).isoformat()

    def fake_urlopen(request, timeout=20):
        requests.append((request.get_method(), request.full_url, timeout))
        if request.get_method() == "GET":
            payload = {"workflow_runs":[{
                "id": 51731191587, "status": "in_progress",
                "created_at": old, "run_started_at": old,
            }]}
            return FakeResponse(200, json.dumps(payload).encode())
        return FakeResponse(202)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    heal.run_watchdog({
        "last_published_at": (fixed_now - timedelta(minutes=10)).isoformat(),
        "next_publish_interval_minutes": 40,
    })
    assert [item[0] for item in requests] == ["GET"]
    output = capsys.readouterr().out
    assert "DAYAN_WATCHDOG_MAIN_ACTIVE" in output


def test_safe_repair_candidates_prioritize_newest_published_video(monkeypatch):
    fixed_now = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(heal, "now", lambda: fixed_now)
    reviews = [
        {
            "source_message_id": 21701,
            "product_code": "51668",
            "destination_message_id": 81,
            "published_at": (fixed_now - timedelta(hours=5)).isoformat(),
        },
        {
            "source_message_id": 21702,
            "product_code": "51669",
            "destination_message_id": 82,
            "published_at": (fixed_now - timedelta(hours=1)).isoformat(),
        },
    ]
    retry_row = {
        "status": "retry",
        "submission_started": False,
        "error_code": "rubika_video_upload_network_failure_before_publication",
    }
    state = {
        "review_shorts": reviews,
        "external_delivery_ledger": {
            "21701:51668": {"destinations": {"rubika": dict(retry_row)}},
            "21702:51669": {"destinations": {"rubika": dict(retry_row)}},
        },
    }

    choices = heal.candidates(state)

    assert [item["source_message_id"] for item in choices] == [21702, 21701]


def test_aparat_verification_prioritizes_newest_publications(monkeypatch):
    import dayan_engine.destinations.aparat as aparat

    fixed_now = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(heal, "now", lambda: fixed_now)
    reviews = []
    ledger = {}
    for index in range(5):
        source_id = 21800 + index
        code = str(51660 + index)
        key = f"{source_id}:{code}"
        reviews.append({
            "source_message_id": source_id,
            "product_code": code,
            "destination_message_id": 90 + index,
            "published_at": (fixed_now - timedelta(hours=5 - index)).isoformat(),
        })
        ledger[key] = {"destinations": {"aparat": {
            "status": "uploaded_unverified_visibility",
            "video_hash": f"hash-{code}",
        }}}
    state = {"review_shorts": reviews, "external_delivery_ledger": ledger}
    verified_titles = []

    monkeypatch.setattr(
        heal,
        "qa_context",
        lambda review: (
            None, None, f"عنوان محصول {review['product_code']}", None
        ),
    )
    def verify(video_hash, title, *, env=None, max_attempts=3, retry_delay_seconds=1):
        verified_titles.append(title)
        return {"verified": False, "reason": "not_public_yet"}

    monkeypatch.setattr(aparat, "verify_uploaded_aparat_video_with_retries", verify)

    checked = heal.verify_existing(state)

    assert checked == heal.VERIFY_LIMIT
    assert verified_titles == [
        "عنوان محصول 51664",
        "عنوان محصول 51663",
        "عنوان محصول 51662",
        "عنوان محصول 51661",
    ]



def test_claim_batch_groups_every_safe_destination_for_the_newest_video(monkeypatch):
    current = datetime.now(timezone.utc)
    monkeypatch.setenv("APARAT_COOKIE_HEADER", "AuthV1=test")
    monkeypatch.setenv("OFFERCHIN_TELEGRAM_BOT_TOKEN", "telegram-test")
    monkeypatch.setenv("OFFERCHIN_TELEGRAM_CHAT_ID", "@OfferChin")
    monkeypatch.delenv("DAYAN_SELF_HEAL_DESTINATION_FILTER", raising=False)
    reviews = [
        {
            "source_message_id": 21901,
            "product_code": "52001",
            "destination_message_id": 101,
            "published_at": (current - timedelta(hours=1)).isoformat(),
        },
        {
            "source_message_id": 21900,
            "product_code": "52000",
            "destination_message_id": 100,
            "published_at": (current - timedelta(hours=2)).isoformat(),
        },
    ]
    retry = {
        "status": "retry",
        "submission_started": False,
        "error_code": "pre_submit_network_error",
    }
    state = {
        "review_shorts": reviews,
        "external_delivery_ledger": {
            "21901:52001": {"destinations": {
                "aparat": dict(retry),
                "telegram": dict(retry),
                "bale": {
                    "status": "upload_result_unknown",
                    "submission_started": True,
                    "error_code": "response_lost_after_submit",
                },
            }},
            "21900:52000": {"destinations": {"aparat": dict(retry)}},
        },
    }

    claim = heal.claim_batch(state)

    assert claim is not None
    assert claim["key"] == "21901:52001"
    assert {item["destination"] for item in claim["items"]} == {"aparat", "telegram"}
    assert "bale" not in {item["destination"] for item in claim["items"]}
    assert len(claim["items"]) == 2


def test_batch_arm_and_attempt_upload_each_destination_independently(monkeypatch):
    current = datetime.now(timezone.utc)
    monkeypatch.setenv("APARAT_COOKIE_HEADER", "AuthV1=test")
    monkeypatch.setenv("OFFERCHIN_TELEGRAM_BOT_TOKEN", "telegram-test")
    monkeypatch.setenv("OFFERCHIN_TELEGRAM_CHAT_ID", "@OfferChin")
    state = {
        "review_shorts": [{
            "source_message_id": 21902,
            "product_code": "52002",
            "destination_message_id": 102,
            "published_at": (current - timedelta(minutes=30)).isoformat(),
        }],
        "external_delivery_ledger": {
            "21902:52002": {"destinations": {
                "aparat": {
                    "status": "retry",
                    "submission_started": False,
                    "error_code": "aparat_connection_timeout",
                },
                "telegram": {
                    "status": "retry",
                    "submission_started": False,
                    "error_code": "telegram_connection_timeout",
                },
            }},
        },
    }
    claim = heal.claim_batch(state)
    assert claim is not None
    heal.arm_claim(state)
    assert state["delivery_repair_claim"]["status"] == "attempting"
    assert all(
        state["external_delivery_ledger"]["21902:52002"]["destinations"][dest]["status"]
        == "repair_in_progress"
        for dest in ("aparat", "telegram")
    )

    monkeypatch.setattr(
        heal, "qa_context",
        lambda _review: ("https://qa.example/video.mp4", "caption", "عنوان محصول", "شرح"),
    )
    monkeypatch.setattr(
        heal, "_read_url",
        lambda *args, **kwargs: bytes.fromhex("000000186674797069736f6d") + b"x" * 2048,
    )
    observed = {}
    def fake_publish(video, title, description, *, env=None, messenger_caption=None):
        observed["allowlist"] = env.get("DAYAN_DESTINATION_ALLOWLIST")
        return {
            "aparat": {
                "status": "uploaded",
                "url": "https://aparat.example/v/ok",
                "visibility": "public",
                "submission_started": True,
            },
            "telegram": {
                "status": "retry",
                "error_code": "telegram_failed_before_send",
                "submission_started": False,
            },
        }
    monkeypatch.setattr(heal, "publish_to_destinations", fake_publish)

    heal.attempt_claim(state)

    ledger = state["external_delivery_ledger"]["21902:52002"]["destinations"]
    assert observed["allowlist"] == "aparat,telegram"
    assert ledger["aparat"]["status"] == "uploaded"
    assert ledger["telegram"]["status"] == "retry"
    assert state["delivery_repair_claim"] is None
    assert len(state["delivery_repair_history"]["21902:52002:aparat"]) == 1
    assert len(state["delivery_repair_history"]["21902:52002:telegram"]) == 1


def test_expired_batch_after_send_boundary_marks_every_destination_unknown(monkeypatch):
    current = datetime.now(timezone.utc)
    monkeypatch.setattr(heal, "now", lambda: current)
    state = {
        "delivery_repair_claim": {
            "key": "21903:52003",
            "status": "attempting",
            "claimed_at": (current - timedelta(minutes=31)).isoformat(),
            "items": [{"destination": "aparat"}, {"destination": "telegram"}],
        },
        "review_shorts": [],
        "external_delivery_ledger": {
            "21903:52003": {
                "destinations": {
                    "aparat": {"status": "repair_in_progress"},
                    "telegram": {"status": "repair_in_progress"},
                }
            }
        },
    }

    heal.expire_claim(state)

    rows = state["external_delivery_ledger"]["21903:52003"]["destinations"]
    assert rows["aparat"]["status"] == "upload_result_unknown"
    assert rows["telegram"]["status"] == "upload_result_unknown"
    assert state["delivery_repair_claim"] is None


def test_filo_login_cooldown_hold_becomes_retryable_after_guard_expires(monkeypatch):
    current = datetime.now(timezone.utc)
    monkeypatch.setattr(heal, "now", lambda: current)
    monkeypatch.setenv("FILO_USER", "user-test")
    monkeypatch.setenv("FILO_PASS", "pass-test")
    state = {
        "review_shorts": [{
            "source_message_id": 21904,
            "product_code": "52004",
            "destination_message_id": 104,
            "published_at": (current - timedelta(hours=1)).isoformat(),
        }],
        "external_delivery_ledger": {
            "21904:52004": {"destinations": {
                "filo": {
                    "status": "login_cooldown_hold",
                    "attempt_started": False,
                    "submission_started": False,
                    "error_code": "filo_login_backoff_active",
                },
            }},
        },
    }

    assert len(heal.candidates(state)) == 1

    guarded = {
        **state,
        "filo_account_login_attempted_at": (current - timedelta(minutes=5)).isoformat(),
        "filo_login_backoff_until": (current + timedelta(minutes=20)).isoformat(),
        "delivery_repair_claim": None,
    }
    assert heal.candidates(guarded) == []


def test_rubika_application_request_rejection_is_not_automatically_retried():
    row = {
        "status": "retry",
        "submission_started": False,
        "error_code": "rubika_video_upload_request_rejected",
    }
    assert not heal.safe_retry("rubika", row)

    state = {
        "review_shorts": [{
            "source_message_id": 21907,
            "product_code": "52007",
            "destination_message_id": 107,
            "published_at": (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat(),
        }],
        "external_delivery_ledger": {
            "21907:52007": {"destinations": {"rubika": dict(row)}},
        },
    }
    assert heal.candidates(state) == []
    migrated = state["external_delivery_ledger"]["21907:52007"]["destinations"]["rubika"]
    assert migrated["status"] == "manual_attention"


def test_rubika_transient_pre_send_failures_remain_recoverable():
    assert heal.safe_retry("rubika", {
        "status": "retry",
        "submission_started": False,
        "error_code": "rubika_video_upload_network_failure_before_publication",
    })
    assert heal.safe_retry("rubika", {
        "status": "retry",
        "submission_started": False,
        "error_code": "rubika_video_upload_http_429",
    })
    assert heal.safe_retry("rubika", {
        "status": "retry",
        "submission_started": False,
        "error_code": "repair_preparation_TimeoutError",
    })


def test_repair_queue_prioritizes_unattempted_items_before_repeat_attempts(monkeypatch):
    current = datetime.now(timezone.utc)
    monkeypatch.setattr(heal, "now", lambda: current)
    retry = {
        "status": "retry",
        "submission_started": False,
        "error_code": "known_pre_submit_failure",
    }
    state = {
        "review_shorts": [
            {
                "source_message_id": 21905,
                "product_code": "52005",
                "destination_message_id": 105,
                "published_at": (current - timedelta(minutes=30)).isoformat(),
            },
            {
                "source_message_id": 21906,
                "product_code": "52006",
                "destination_message_id": 106,
                "published_at": (current - timedelta(minutes=5)).isoformat(),
            },
        ],
        "external_delivery_ledger": {
            "21905:52005": {"destinations": {"aparat": dict(retry)}},
            "21906:52006": {"destinations": {"aparat": dict(retry)}},
        },
        "delivery_repair_history": {
            "21906:52006:aparat": [{"at": (current - timedelta(minutes=20)).isoformat()}],
        },
    }

    choices = heal.candidates(state)

    assert [item["key"] for item in choices] == ["21905:52005", "21906:52006"]
