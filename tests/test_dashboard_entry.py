import pytest
from fastapi.testclient import TestClient
from careerhunter import dashboard_entry as entry


def test_locked_before_credentials(monkeypatch):
    monkeypatch.setenv("CAREERHUNTER_DB_TARGET", "neon")
    monkeypatch.delenv("DASHBOARD_PASSWORD", raising=False)
    monkeypatch.delenv("DASHBOARD_SESSION_SECRET", raising=False)
    with TestClient(entry.create_app()) as client:
        assert client.get("/healthz").status_code == 200
        assert client.get("/readyz").status_code == 503
        assert client.get("/").status_code == 503
        assert client.post("/login").status_code == 404
        assert client.get("/openapi.json").status_code == 404


def test_neon_only(monkeypatch):
    monkeypatch.setenv("CAREERHUNTER_DB_TARGET", "neon")
    monkeypatch.setenv("DASHBOARD_SESSION_SECRET", "x" * 40)
    monkeypatch.setenv("DASHBOARD_PASSWORD", "p" * 20)
    monkeypatch.setenv("CAREERHUNTER_NEON_DATABASE_URL", "sqlite:///bad")
    with pytest.raises(RuntimeError):
        entry.create_app()
    monkeypatch.setenv("CAREERHUNTER_NEON_DATABASE_URL",
                       "postgresql://reader@demo.neon.tech/careerhunter_live")
    assert entry.create_app() is entry.private_site.app
