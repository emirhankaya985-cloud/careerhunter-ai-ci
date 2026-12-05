"""Verify scheduled health checks reject an old live Render release."""
from pathlib import Path


def test_scheduled_health_check_requires_exact_runtime_sha():
    root = Path(__file__).resolve().parents[1]
    workflow = (root / ".github/workflows/site-smoke.yml").read_text(encoding="utf-8")
    assert 'get("/versionz")' in workflow
    assert 'os.environ.get("GITHUB_SHA"' in workflow
    assert 'deployed.strip().lower() != expected' in workflow
    assert 'FAIL: Render live commit differs from GitHub main' in workflow


def test_smoke_failure_does_not_send_notifications():
    workflow = (Path(__file__).resolve().parents[1] /
                ".github/workflows/site-smoke.yml").read_text(encoding="utf-8")
    assert "TELEGRAM_BOT_TOKEN" not in workflow
    assert "site_health_alert" not in workflow
    for route in ("/internal/owner/mail/send", "/internal/cv-vault"):
        assert route in workflow
    assert "if code != 404" in workflow
