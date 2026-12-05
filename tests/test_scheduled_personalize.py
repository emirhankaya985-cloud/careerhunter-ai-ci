"""Read-only CI checks for rules-only scheduled personal match refresh."""
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_scheduled_personalize_uses_rules_mode_and_shared_lock():
    workflow = (ROOT / ".github/workflows/personalize.yml").read_text()
    assert "cron: '50 15 * * 2,5'" in workflow
    assert "SCAN_MODE:" in workflow
    assert 'if [ "$SCAN_MODE" = "ai" ]; then' in workflow
    assert "rescore_existing(os.environ[\"DATABASE_URL\"])" in workflow
    assert "CAREERHUNTER_PROFILE_JSON: ${{ secrets.CAREERHUNTER_PROFILE_JSON }}" in workflow
    assert "careerhunter-production-collector" in workflow
    assert "TELEGRAM_BOT_TOKEN" not in workflow


def test_manual_selection_still_exists():
    workflow = (ROOT / ".github/workflows/personalize.yml").read_text()
    assert "options: [rules, ai]" in workflow
    assert "workflow_dispatch" in workflow
