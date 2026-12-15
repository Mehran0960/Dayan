import pytest

from dayan_engine.config import ConfigurationError, DayanCredentials


def test_credentials_load_from_dayan_prefixed_environment(monkeypatch):
    monkeypatch.setenv("DAYAN_USERNAME", "sample-user")
    monkeypatch.setenv("DAYAN_PASSWORD", "sample-password")
    creds = DayanCredentials.from_env()
    assert creds.username == "sample-user"
    assert creds.password == "sample-password"
    assert "sample-password" not in repr(creds)


def test_credentials_load_from_existing_secret_names(monkeypatch):
    monkeypatch.delenv("DAYAN_USERNAME", raising=False)
    monkeypatch.delenv("DAYAN_PASSWORD", raising=False)
    monkeypatch.setenv("USERNAME", "sample-user")
    monkeypatch.setenv("PASSWORD", "sample-password")
    creds = DayanCredentials.from_env()
    assert creds.username == "sample-user"
    assert creds.password == "sample-password"


def test_missing_credentials_raise_sanitized_error(monkeypatch):
    for name in ("DAYAN_USERNAME", "DAYAN_PASSWORD", "USERNAME", "PASSWORD"):
        monkeypatch.delenv(name, raising=False)

    with pytest.raises(ConfigurationError):
        DayanCredentials.from_env()
