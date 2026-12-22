from __future__ import annotations

from scripts import dayan_rubino_network_probe as probe
from scripts import dayan_rubino_termux_probe as termux_probe


def test_route_available_when_github_can_reach_any_upload_host():
    worker = {"checks": [{"host": "scs448.iranlms.ir", "reachable": False}]}
    direct = [
        {"host": "scs448.iranlms.ir", "reachable": False},
        {"host": "scs444.iranlms.ir", "reachable": True, "http_status": 403},
    ]
    available, _ = probe.evaluate_route(worker, direct)
    assert available is True


def test_route_available_when_cloudflare_can_reach_any_upload_host():
    worker = {"checks": [{"host": "scs413.iranlms.ir", "reachable": True}]}
    available, _ = probe.evaluate_route(worker, [])
    assert available is True


def test_route_fails_closed_when_all_upload_hosts_time_out():
    worker = {"checks": [
        {"host": host, "reachable": False, "error_type": "TimeoutError"}
        for host in probe.UPLOAD_HOSTS
    ]}
    direct = [
        {"host": host, "reachable": False, "error_type": "TimeoutError"}
        for host in probe.UPLOAD_HOSTS
    ]
    available, _ = probe.evaluate_route(worker, direct)
    assert available is False


def test_unknown_hosts_cannot_open_the_recovery_gate():
    worker = {"checks": [
        {"host": "evil.example", "reachable": True},
        {"host": "rubinog2c0.iranlms.ir", "reachable": True},
    ]}
    direct = [{"host": "scs448.iranlms.ir", "reachable": False}]
    available, _ = probe.evaluate_route(worker, direct)
    assert available is False



def test_route_available_from_a_rotated_signed_upload_session():
    signed = {
        "host": "scs731.iranlms.ir",
        "api_host": "rubinog2c19.iranlms.ir",
        "reachable": True,
        "http_status": 405,
        "source": "signed_upload_session",
    }
    available, _ = probe.evaluate_route({}, [], signed)
    assert available is True


def test_signed_session_cannot_open_gate_for_untrusted_host():
    signed = {
        "host": "attacker.example",
        "api_host": "rubinog2c19.iranlms.ir",
        "reachable": True,
        "http_status": 200,
        "source": "signed_upload_session",
    }
    available, _ = probe.evaluate_route({}, [], signed)
    assert available is False


def test_probe_rotates_through_api_hosts_and_persists_cursor(tmp_path, monkeypatch):
    state_path = tmp_path / "state.json"
    state_path.write_text('{"rubino_route_probe_cursor": 0}', encoding="utf-8")
    monkeypatch.setattr(probe, "STATE_PATH", state_path)

    first, _ = probe._take_next_api_host()
    second, _ = probe._take_next_api_host()

    assert first == probe.API_HOSTS[0]
    assert second == probe.API_HOSTS[1]
    saved = __import__("json").loads(state_path.read_text(encoding="utf-8"))
    assert saved["rubino_route_probe_cursor"] == 2


def test_probe_rotates_four_api_hosts_per_recovery_check(tmp_path, monkeypatch):
    state_path = tmp_path / "state.json"
    state_path.write_text('{"rubino_route_probe_cursor": 0}', encoding="utf-8")
    monkeypatch.setattr(probe, "STATE_PATH", state_path)

    hosts, saved = probe._take_next_api_hosts(4)

    assert hosts == list(probe.API_HOSTS[:4])
    assert saved["rubino_route_probe_cursor"] == 4
    next_hosts, _ = probe._take_next_api_hosts(4)
    assert next_hosts == list(probe.API_HOSTS[4:8])


def test_termux_probe_rotates_and_persists_api_hosts(tmp_path, monkeypatch):
    state_path = tmp_path / "route-state.json"
    monkeypatch.setattr(termux_probe, "STATE_PATH", state_path)

    first = termux_probe.next_api_hosts()
    second = termux_probe.next_api_hosts()

    assert first == list(termux_probe.API_HOSTS[:4])
    assert second == list(termux_probe.API_HOSTS[4:8])
    saved = __import__("json").loads(state_path.read_text(encoding="utf-8"))
    assert saved["cursor"] == 8


def test_termux_profile_extraction_uses_only_profile_records():
    payload = {
        "data": {
            "profiles": [
                {"id": "owned-profile", "username": "OfferChin"},
                {"profile_id": "other-profile"},
            ]
        },
        "not_profiles": [{"id": "must-not-be-collected"}],
    }
    profiles = termux_probe.extract_profiles(payload)
    assert profiles == [
        {"id": "owned-profile", "username": "OfferChin"},
        {"profile_id": "other-profile"},
    ]


def test_termux_probe_signed_media_host_validation():
    assert termux_probe.UPLOAD_HOST_PATTERN.fullmatch("scs448.iranlms.ir")
    assert not termux_probe.UPLOAD_HOST_PATTERN.fullmatch("evil.example")
    assert not termux_probe.UPLOAD_HOST_PATTERN.fullmatch("rubinog2c0.iranlms.ir")


def test_termux_head_probe_uses_stdlib_and_returns_http_status(monkeypatch):
    class Response:
        status = 405

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    calls = []

    def fake_urlopen(request, timeout):
        calls.append((request.get_method(), timeout, request.full_url))
        return Response()

    monkeypatch.setattr(termux_probe, "urlopen", fake_urlopen)
    status = termux_probe.head_signed_upload_url("https://scs448.iranlms.ir/signed")
    assert status == 405
    assert calls == [("HEAD", 18, "https://scs448.iranlms.ir/signed")]


def test_termux_head_probe_treats_http_error_as_reachable(monkeypatch):
    from urllib.error import HTTPError

    def fake_urlopen(request, timeout):
        raise HTTPError(request.full_url, 403, "Forbidden", {}, None)

    monkeypatch.setattr(termux_probe, "urlopen", fake_urlopen)
    assert termux_probe.head_signed_upload_url(
        "https://scs448.iranlms.ir/signed"
    ) == 403
