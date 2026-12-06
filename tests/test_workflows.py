from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_hourly_collection_and_recovery_workflows_are_scan_only():
    daily = (ROOT / ".github/workflows/daily.yml").read_text(encoding="utf-8")
    recovery = (ROOT / ".github/workflows/daily-recovery.yml").read_text(encoding="utf-8")
    assert "cron: '17 * * * *'" in daily
    assert "cron: '45 * * * *'" in recovery
    assert "python -m careerhunter run --slot jobs" in daily
    assert "python -m careerhunter.owner_email_digest" in daily
    assert "python -m careerhunter.telegram_github --digest" in daily
    assert "NTFY_TOPIC" not in daily
    for token in ("CAREERHUNTER_GMAIL_SEND_ENABLED",
                  "CAREERHUNTER_GMAIL_AUTO_OUTREACH_ENABLED"):
        assert token not in daily
    assert "contents: read" in daily
    assert "cancel-in-progress: false" in daily


def test_mail_cv_and_followup_scheduled_workers_are_absent():
    workflows = ROOT / ".github/workflows"
    for name in ("telegram-mail-approvals.yml", "gmail-send-preflight.yml",
                 "gmail-review.yml", "gmail-owner-self-test.yml",
                 "gmail-acceptance.yml", "cv-vault-preflight.yml", "followup-reminder.yml"):
        assert not (workflows / name).exists()
    for name in ("telegram-report.yml", "telegram-pairing.yml", "telegram-smoke.yml",
                 "weekly-production-report.yml", "weekly.yml"):
        assert not (workflows / name).exists()


def test_read_only_live_acceptance_checks_disabled_mail_cv_and_application_routes():
    acceptance = (ROOT / ".github/workflows/v2-production-acceptance.yml").read_text(
        encoding="utf-8"
    )
    assert 'if code != 404' in acceptance
    for path in ("/internal/gmail/review-summary", "/internal/owner/mail/send",
                 "/internal/cv-vault", "/internal/followups/due"):
        assert path in acceptance


def test_mail_cv_and_application_followup_capabilities_are_removed():
    source = ROOT / "src/careerhunter"
    for name in (
        "application_actions.py", "cv_vault.py", "gmail_acceptance.py",
        "gmail_ledger.py", "gmail_outbound_api.py", "gmail_reader.py",
        "gmail_self_test.py", "gmail_send.py", "gmail_send_preflight.py",
        "telegram_followups.py", "telegram_mail_approval.py",
        "telegram_mail_review.py", "telegram_mail_worker.py",
    ):
        assert not (source / name).exists()


def test_only_telegram_digest_notification_is_enabled():
    workflows = ROOT / ".github/workflows"
    daily = (workflows / "daily.yml").read_text(encoding="utf-8")
    recovery = (workflows / "daily-recovery.yml").read_text(encoding="utf-8")
    live_check = (workflows / "e2e-verification.yml").read_text(encoding="utf-8")
    disabled = ("telegram-report.yml", "telegram-pairing.yml", "telegram-smoke.yml",
                "weekly-production-report.yml", "weekly.yml")
    for name in disabled:
        assert not (workflows / name).exists()
    contents = [path.read_text(encoding="utf-8") for path in workflows.glob("*.yml")]
    assert "TELEGRAM_BOT_TOKEN" in daily
    assert "TELEGRAM_CHAT_ID" in daily
    for content in (recovery, live_check, *[item for item in contents if item != daily]):
        assert "TELEGRAM_BOT_TOKEN" not in content
        assert "TELEGRAM_CHAT_ID" not in content
    email_smoke = (workflows / "owner-email-smoke.yml").read_text(encoding="utf-8")
    for content in [item for item in contents if item not in (daily, email_smoke)]:
        assert "GMAIL_SEND" not in content
    for content in contents:
        assert "NTFY_TOPIC" not in content


def test_private_dashboard_has_no_mail_cv_application_or_followup_routes():
    from careerhunter.private_site import app

    paths = {getattr(route, "path", "") for route in app.routes}
    forbidden = ("/applications", "/internal/owner/mail", "/internal/owner/cv",
                 "/internal/cv-vault", "/internal/gmail", "/internal/followups",
                 "/internal/owner/job-review")
    assert not [path for path in paths for prefix in forbidden if path.startswith(prefix)]


def test_no_linkedin_automation_module_exists():
    python_files = list((ROOT / "src").rglob("*.py"))
    content = "\n".join(path.read_text(encoding="utf-8") for path in python_files)
    forbidden = ["linkedin_cookie", "send_connection_request",
                 "import selenium", "from selenium",
                 "import playwright", "from playwright"]
    assert not any(term in content.lower() for term in forbidden)
