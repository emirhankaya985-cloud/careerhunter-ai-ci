from pathlib import Path

import yaml


def test_hourly_workflow_does_not_run_automatic_employer_mail():
    root = Path(__file__).resolve().parents[1]
    text = (root / ".github/workflows/daily.yml").read_text()
    steps = yaml.safe_load(text)["jobs"]["collect"]["steps"]
    commands = [str(step.get("run", "")) for step in steps]
    assert not any("auto_apply_mailer" in command for command in commands)
    assert any("careerhunter run --slot jobs" in command for command in commands)
    assert any("careerhunter.webhook_digest" in command for command in commands)
    assert any("careerhunter.telegram_github --digest" in command for command in commands)
