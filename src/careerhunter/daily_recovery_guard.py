"""Idempotent, zero-secret GitHub recovery guard for hourly CareerHunter scans.

Run after the normal collection window. One recovery dispatch at most per UTC
hour; never restart an in-flight scan or duplicate a successful collection.
This agent cannot access production DB credentials, the private CV, or Telegram.
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

REPOSITORY = "emirhankaya985-cloud/careerhunter-ai-ci"
WORKFLOW = "daily.yml"
PROOF_WORKFLOW = "ranking-proof-20261211.yml"
BACKSTOP_AGE = timedelta(minutes=90)
ACTIVE = {"queued", "in_progress", "requested", "waiting", "pending"}
API_ROOT = "https://api.github.com/repos/" + REPOSITORY
USER_AGENT = "CareerHunter-Recovery-Guard/1.0"


def _created_at(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt.astimezone(timezone.utc) if dt.tzinfo is not None else None


def decision(runs: list[dict], now: datetime) -> str:
    """Choose healthy, running, already_retried, or dispatch for this UTC hour."""
    now = now.astimezone(timezone.utc)
    window_start = now.replace(minute=0, second=0, microsecond=0)
    current = []
    active = []
    for run in runs:
        if not isinstance(run, dict) or run.get("head_branch") != "main":
            continue
        if run.get("status") in ACTIVE:
            active.append(run)
        started = _created_at(run.get("created_at"))
        if started is not None and window_start <= started <= now:
            current.append(run)

    if any(run.get("status") == "completed" and
           run.get("conclusion") == "success" for run in current):
        return "healthy"
    if active:
        return "running"
    # A manual run OR a previous watchdog dispatch counts as this hour's
    # single recovery. This guard must never create a retry loop.
    if any(run.get("event") == "workflow_dispatch" for run in current):
        return "already_retried"
    return "dispatch"


def _request(url: str, token: str, body: bytes | None = None) -> dict | None:
    headers = {
        "Authorization": "Bearer " + token,
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": USER_AGENT,
    }
    if body is not None:
        headers["Content-Type"] = "application/json"
    request = Request(url, data=body, method="POST" if body is not None else "GET",
                      headers=headers)
    with urlopen(request, timeout=25) as response:
        if body is not None:
            if response.status != 204:
                raise RuntimeError("GitHub did not accept dispatch")
            return None
        if response.status != 200:
            raise RuntimeError("GitHub workflow history unavailable")
        parsed = json.load(response)
        if not isinstance(parsed, dict):
            raise RuntimeError("GitHub workflow history invalid")
        return parsed


def _history(workflow: str, token: str, fetch) -> list[dict]:
    result = fetch(f"{API_ROOT}/actions/workflows/{workflow}/runs?branch=main&per_page=50", token)
    if not isinstance(result, dict) or not isinstance(result.get("workflow_runs"), list):
        raise RuntimeError("GitHub did not return the expected workflow list")
    return [run for run in result["workflow_runs"] if isinstance(run, dict)
            and run.get("head_branch") == "main"]


def _within_backstop_window(item: dict, now: datetime, key: str) -> bool:
    stamp = _created_at(item.get(key))
    return stamp is not None and now - BACKSTOP_AGE <= stamp <= now


def backstop_decision(regular: list[dict], proof: list[dict], now: datetime,
                      token: str, fetch) -> str:
    """Use the existing daily health tick only when all scan paths are stale."""
    if any(item.get("status") in ACTIVE for item in (*regular, *proof)):
        return "running"
    if any(item.get("conclusion") == "success"
           and _within_backstop_window(item, now, "updated_at") for item in regular):
        return "healthy"
    if any(item.get("event") == "workflow_dispatch"
           and _within_backstop_window(item, now, "created_at") for item in regular):
        return "already_retried"
    for item in proof:
        if item.get("conclusion") != "success" or not _within_backstop_window(
                item, now, "updated_at"):
            continue
        run_id = item.get("id")
        if type(run_id) is not int or run_id <= 0:
            raise RuntimeError("GitHub returned an invalid recovery run ID")
        result = fetch(f"{API_ROOT}/actions/runs/{run_id}/jobs", token)
        if not isinstance(result, dict) or not isinstance(result.get("jobs"), list):
            raise RuntimeError("GitHub did not return recovery proof steps")
        if any(step.get("conclusion") == "success"
               for job in result["jobs"] if job.get("name") == "scan-only"
               for step in job.get("steps", [])
               if step.get("name") == "Refresh ATS records without outreach"):
            return "healthy"
    return "dispatch"


def run(*, token: str, repo: str, ref: str, event: str,
        now: datetime | None = None, fetch=_request, backstop: bool = False,
        expected_sha: str | None = None) -> str:
    # Production guard cannot be repurposed by fork PRs or arbitrary branches.
    if repo != REPOSITORY or ref != "refs/heads/main":
        raise RuntimeError("Recovery limited to the exact production main branch")
    if event not in {"schedule", "workflow_dispatch"} and not (
            backstop and event == "push"):
        raise RuntimeError("Recovery requires a scheduled, owner-triggered or verified release run")
    if backstop and event not in {"schedule", "push"}:
        raise RuntimeError("The E2E backstop requires its scheduled event or a verified release")
    if not token:
        raise RuntimeError("GitHub Actions recovery token is missing")
    if event == "push":
        if (not expected_sha or len(expected_sha) != 40
                or any(char not in "0123456789abcdef" for char in expected_sha)):
            raise RuntimeError("Release recovery requires an exact main commit")
        current = fetch(API_ROOT + "/commits/main", token)
        if not isinstance(current, dict) or not isinstance(current.get("sha"), str):
            raise RuntimeError("Cannot verify the current production commit")
        if current["sha"] != expected_sha:
            return "superseded_release"
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    # GitHub can deliver a previous hour's :45/:55 guard after midnight/hour rollover.
    # It must not race the new hour's :21 primary or the independent recovery.
    # Keep the regular scheduled guard inside its existing :45–:59 window.
    # The daily E2E backstop and explicitly triggered guard retain their own policy.
    if event == "schedule" and not backstop and now.minute < 45:
        return "before_recovery_window"
    regular = _history(WORKFLOW, token, fetch)
    choice = (backstop_decision(regular, _history(PROOF_WORKFLOW, token, fetch), now, token, fetch)
              if backstop else decision(regular, now))
    if choice != "dispatch":
        return choice

    # A dispatch is permissible only when no scan has succeeded, is running,
    # or has already been manually retried in this UTC hour.
    body = json.dumps({"ref": "main"}, separators=(",", ":")).encode("utf-8")
    fetch(API_ROOT + "/actions/workflows/" + WORKFLOW + "/dispatches", token, body)
    return "recovery_dispatched"


def main() -> int:
    try:
        result = run(token=os.getenv("GH_TOKEN", ""),
                     repo=os.getenv("GITHUB_REPOSITORY", ""),
                     ref=os.getenv("GITHUB_REF", ""),
                     event=os.getenv("GITHUB_EVENT_NAME", ""),
                     backstop=os.getenv("CAREERHUNTER_E2E_BACKSTOP") == "true",
                     expected_sha=os.getenv("GITHUB_SHA"))
    except (RuntimeError, HTTPError, URLError, TimeoutError, ValueError, OSError):
        # Avoid showing token-bearing HTTP exception URLs in runner logs.
        print("FAIL: CareerHunter daily recovery guard could not verify/dispatch")
        return 1
    print("CareerHunter daily recovery guard:", result)
    output = os.getenv("GITHUB_STEP_SUMMARY")
    if output:
        with open(output, "a", encoding="utf-8") as file:
            file.write("### Daily recovery guard\n\nResult: " + result + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
