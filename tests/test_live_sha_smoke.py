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


def test_hosted_viewer_is_optional_for_scheduled_operations():
    root = Path(__file__).resolve().parents[1]
    workflows = root / ".github/workflows"
    smoke = (workflows / "site-smoke.yml").read_text()
    assert "workflow_dispatch:" in smoke and "schedule:" not in smoke
    for path in workflows.glob("*.yml"):
        content = path.read_text()
        if "\n  schedule:" in content:
            assert "onrender.com" not in content
            assert "render_scan_client" not in content
    report = (workflows / "storage-check.yml").read_text()
    assert "conn.read_only = True" in report
    assert "jobs_processed > 0" in report
    assert "GITHUB_STEP_SUMMARY" in report
    for module in ("telegram_github.py", "daily_new_jobs.py", "notifications/telegram.py"):
        text = (root / "src/careerhunter" / module).read_text()
        assert "onrender.com" not in text
        assert "storage-check.yml" in text
