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
