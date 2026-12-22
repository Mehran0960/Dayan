from __future__ import annotations

from urllib.error import HTTPError

from scripts import dayan_rubino_termux_upload_smoke as smoke


def test_one_byte_upload_posts_once_and_requires_provider_receipt(monkeypatch):
    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return b'{"data":{"hash_file_receive":"temporary-receipt"}}'

    calls = []

    class FakeOpener:
        def open(self, request, timeout):
            calls.append((request, timeout))
            assert request.get_method() == "POST"
            assert request.data == bytes([0])
            assert request.get_header("Part-number") == "1"
            assert request.get_header("Total-part") == "1"
            assert request.get_header("Content-length") == "1"
            return Response()

    handlers = []

    def fake_build_opener(handler):
        handlers.append(handler)
        return FakeOpener()

    monkeypatch.setattr(smoke, "build_opener", fake_build_opener)
    result = smoke.post_one_byte(
        "https://scs425.iranlms.ir/signed-upload",
        "local-auth",
        "temporary-file-id",
        "temporary-upload-token",
    )

    assert result == {
        "uploaded": True,
        "http_status": 200,
        "error_type": "",
    }
    assert len(calls) == 1
    assert calls[0][1] == 35
    assert len(handlers) == 1
    assert handlers[0].redirect_request(None, None, 302, "Found", {}, "https://evil.example/") is None


def test_ambiguous_or_failed_upload_is_never_retried(monkeypatch):
    calls = []

    class FakeOpener:
        def open(self, request, timeout):
            calls.append(request)
            raise HTTPError(request.full_url, 503, "Unavailable", {}, None)

    monkeypatch.setattr(smoke, "build_opener", lambda handler: FakeOpener())
    result = smoke.post_one_byte(
        "https://scs425.iranlms.ir/signed-upload",
        "local-auth",
        "temporary-file-id",
        "temporary-upload-token",
    )

    assert result == {
        "uploaded": False,
        "http_status": 503,
        "error_type": "HTTPError",
    }
    assert len(calls) == 1


def test_upload_smoke_rejects_untrusted_host_before_network(monkeypatch):
    def should_not_run(*args, **kwargs):
        raise AssertionError("network must not be called for an untrusted host")

    monkeypatch.setattr(smoke, "build_opener", should_not_run)
    result = smoke.post_one_byte(
        "https://evil.example/signed-upload",
        "local-auth",
        "temporary-file-id",
        "temporary-upload-token",
    )

    assert result["uploaded"] is False
    assert result["error_type"] == "invalid_upload_session"
