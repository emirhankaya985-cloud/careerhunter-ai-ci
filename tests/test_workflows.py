from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_daily_scheduler_runs_collector_directly_in_github_actions():
    daily = (ROOT / ".github/workflows/daily.yml").read_text(encoding="utf-8")
    assert "workflow_dispatch:" in daily
    assert "cron: '17 * * * *'" in daily
    assert daily.count("cron:") == 1
    assert "concurrency:" in daily
    assert "id-token: write" not in daily
    assert "contents: read" in daily
    assert "DATABASE_URL: ${{ secrets.DATABASE_URL }}" in daily
    assert "CAREERHUNTER_GMAIL_AUTO_OUTREACH_ENABLED: ${{ secrets.CAREERHUNTER_GMAIL_AUTO_OUTREACH_ENABLED }}" in daily
    assert "CAREERHUNTER_GMAIL_AUTO_TEMPLATE_APPROVED: ${{ secrets.CAREERHUNTER_GMAIL_AUTO_TEMPLATE_APPROVED }}" in daily
    assert "CAREERHUNTER_GMAIL_SEND_ENABLED: ${{ secrets.CAREERHUNTER_GMAIL_SEND_ENABLED }}" in daily
    assert "GMAIL_SEND_REFRESH_TOKEN: ${{ secrets.GMAIL_SEND_REFRESH_TOKEN }}" in daily
    assert '"Automatic outreach is enabled but its approved template' in daily
    assert "python -m careerhunter run --slot jobs" in daily
    assert "render_scan_client.py" not in daily
    assert "git push" not in daily


def test_daily_workflows_have_one_expected_collector_schedule():
    workflows = ROOT / ".github/workflows"
    schedules = {}
    for path in workflows.glob("*.yml"):
        text = path.read_text(encoding="utf-8")
        if "name: Hourly Career Intelligence" in text:
            schedules[path.name] = [line.strip() for line in text.splitlines()
                                    if "cron:" in line]
    assert schedules == {"daily.yml": ["- cron: '17 * * * *'"]}


def test_gmail_preflight_tracks_the_current_outreach_template_version():
    preflight = (ROOT / "src/careerhunter/gmail_send_preflight.py").read_text(
        encoding="utf-8"
    )
    assert "from .automatic_outreach import TEMPLATE_VERSION" in preflight
    assert '== TEMPLATE_VERSION' in preflight


def test_legacy_workflows_are_manual_only_without_collector_secrets():
    weekly = (ROOT / ".github/workflows/weekly.yml").read_text(encoding="utf-8")
    four = (ROOT / ".github/workflows/four-country-verification.yml").read_text(
        encoding="utf-8")
    assert "workflow_dispatch:" in weekly
    assert "workflow_dispatch:" in four
    assert "schedule:" not in weekly
    assert "schedule:" not in four


def test_no_linkedin_automation_module_exists():
    python_files = list((ROOT / "src").rglob("*.py"))
    content = "\\n".join(path.read_text(encoding="utf-8") for path in python_files)
    forbidden = ["linkedin_cookie", "send_connection_request",
                 "import selenium", "from selenium",
                 "import playwright", "from playwright"]
    assert not any(term in content.lower() for term in forbidden)


def test_optional_gmail_and_followup_jobs_run_in_github_actions():
    mail = (ROOT / ".github/workflows/gmail-review.yml").read_text(encoding="utf-8")
    follow = (ROOT / ".github/workflows/followup-reminder.yml").read_text(encoding="utf-8")
    assert "cron: '50 8 * * *'" in mail
    assert "CAREERHUNTER_GMAIL_REVIEW_ENABLED" not in mail
    assert "workflow_dispatch:" in mail
    assert "id-token: write" not in mail and "id-token: write" not in follow
    assert "refs/heads/main" in mail and "refs/heads/main" in follow
    assert "GMAIL_READONLY_REFRESH_TOKEN: ${{ secrets.GMAIL_READONLY_REFRESH_TOKEN }}" in mail
    assert "GMAIL_READONLY_CLIENT_SECRET: ${{ secrets.GMAIL_READONLY_CLIENT_SECRET }}" in mail
    assert "DATABASE_URL: ${{ secrets.DATABASE_URL }}" in follow
    assert "telegram_mail_review" in mail
    assert "telegram_followups" in follow


def test_v2_production_acceptance_is_manual_and_never_modifies_data():
    target = ROOT / ".github/workflows/v2-production-acceptance.yml"
    content = target.read_text(encoding="utf-8")
    assert "workflow_dispatch:" in content
    assert "schedule:" not in content
    assert "id-token: write" not in content
    assert "contents: read" in content
    assert "DATABASE_URL" not in content
    assert "secrets." not in content
    assert "/internal/followups/due" in content
    assert "/internal/gmail/review-summary" in content
    assert "NO CLAIM:" in content


def test_gmail_readonly_acceptance_runs_after_oauth_code_changes():
    target = ROOT / ".github/workflows/gmail-acceptance.yml"
    content = target.read_text(encoding="utf-8")
    assert "workflow_dispatch:" in content
    assert "src/careerhunter/gmail_acceptance.py" in content
    assert "src/careerhunter/gmail_reader.py" in content
    assert "Gmail Readonly" in content
    assert "GMAIL_READONLY_REFRESH_TOKEN: ${{ secrets.GMAIL_READONLY_REFRESH_TOKEN }}" in content
    assert "careerhunter.render_scan_client" not in content


def test_cv_vault_actions_preflight_requires_both_tables():
    target = ROOT / ".github/workflows/cv-vault-preflight.yml"
    content = target.read_text(encoding="utf-8")
    assert "from careerhunter.cv_vault import _key, history, vault" in content
    assert "inspector.has_table(vault.name)" in content
    assert "inspector.has_table(history.name)" in content
    assert "vault_table_exists and history_table_exists" in content
    assert '"cv_upload_performed": False' in content


def test_cv_vault_preflight_calls_signed_render_runtime_check():
    target = ROOT / ".github/workflows/cv-vault-preflight.yml"
    content = target.read_text(encoding="utf-8")
    assert "id-token: write" in content
    assert 'call("/internal/cv-vault/preflight")' in content
    assert "Render CV vault preflight is blocked" in content
    assert "cv_upload_performed" in content


def test_weekly_report_jobs_install_runtime_dependencies():
    target = ROOT / ".github/workflows/weekly-production-report.yml"
    content = target.read_text(encoding="utf-8")
    weekly_summary, alert_failure = content.split("  alert_failure:", maxsplit=1)
    install = "python -m pip install -e ."
    assert install in weekly_summary
    assert install in alert_failure
