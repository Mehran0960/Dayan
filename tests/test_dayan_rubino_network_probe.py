from __future__ import annotations

from scripts import dayan_rubino_network_probe as probe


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
