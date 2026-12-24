"""Deterministic recovery behavior tests; never hit GitHub or Telegram."""
from datetime import datetime, timedelta, timezone

import pytest

from careerhunter.daily_recovery_guard import REPOSITORY, decision, run


NOW = datetime(2026, 10, 30, 9, 45, tzinfo=timezone.utc)


def scan(*, hour=9, minute=17, status="completed", conclusion="failure",
         event="schedule", branch="main"):
    return {
        "created_at": NOW.replace(hour=hour, minute=minute).isoformat(),
        "status": status,
        "conclusion": conclusion,
        "event": event,
        "head_branch": branch,
    }


@pytest.mark.parametrize(("history", "expected"), [
    ([scan(conclusion="success")], "healthy"),
    ([scan(status="in_progress", conclusion=None)], "running"),
    ([scan(status="queued", conclusion=None)], "running"),
    ([scan(event="workflow_dispatch")], "already_retried"),
    ([scan()], "dispatch"),
    ([], "dispatch"),
    ([scan(conclusion="success", branch="untrusted-branch")], "dispatch"),
    ([scan(event="workflow_dispatch", conclusion="success")], "healthy"),
    ([scan(hour=8, conclusion="success")], "dispatch"),
])
def test_recovery_decisions(history, expected):
    assert decision(history, NOW) == expected


def test_previous_hours_success_does_not_mask_missing_current_run():
    previous = scan(conclusion="success")
    previous["created_at"] = (NOW - timedelta(hours=1)).isoformat()
    assert decision([previous], NOW) == "dispatch"


def test_invalid_created_at_cannot_claim_success():
    record = scan(conclusion="success")
    record["created_at"] = "not a timestamp"
    assert decision([record], NOW) == "dispatch"


def test_later_hour_success_does_not_claim_current_hour_healthy():
    assert decision([scan(hour=10, conclusion="success")], NOW) == "dispatch"


def test_previous_hour_in_progress_scan_blocks_duplicate_dispatch():
    assert decision([scan(hour=8, status="in_progress", conclusion=None)], NOW) == "running"


def test_guard_dispatches_exactly_once_when_missing():
    seen = []

    def fetch(url, token, body=None):
        assert token == "unit-test-token"
        seen.append((url, body))
        if body is None:
            return {"workflow_runs": [scan(conclusion="failure")]}
        assert body == b'{"ref":"main"}'
        return None

    result = run(token="unit-test-token", repo=REPOSITORY,
                 ref="refs/heads/main", event="schedule",
                 now=NOW, fetch=fetch)
    assert result == "recovery_dispatched"
    assert len(seen) == 2
    assert seen[0][1] is None and seen[1][1] is not None
    assert seen[1][0].endswith("/actions/workflows/daily.yml/dispatches")


def test_guard_never_dispatches_when_successful_or_already_retried():
    for current in [scan(conclusion="success"), scan(event="workflow_dispatch")]:
        seen = []

        def fetch(url, token, body=None):
            seen.append((url, body))
            assert body is None
            return {"workflow_runs": [current]}

        result = run(token="unit-test-token", repo=REPOSITORY,
                     ref="refs/heads/main", event="schedule",
                     now=NOW, fetch=fetch)
        assert result in {"healthy", "already_retried"}
        assert len(seen) == 1


@pytest.mark.parametrize(("repo", "ref", "event", "token"), [
    ("other/repo", "refs/heads/main", "schedule", "test"),
    (REPOSITORY, "refs/heads/feature", "schedule", "test"),
    (REPOSITORY, "refs/heads/main", "pull_request", "test"),
    (REPOSITORY, "refs/heads/main", "schedule", ""),
])
def test_untrusted_context_cannot_dispatch(repo, ref, event, token):
    def no_network(*args, **kwargs):
        raise AssertionError("Network must not be called")

    with pytest.raises(RuntimeError):
        run(token=token, repo=repo, ref=ref, event=event,
            now=NOW, fetch=no_network)


def test_missing_or_invalid_api_response_aborts_without_dispatch():
    for payload in [{}, {"workflow_runs": None}, []]:
        calls = []

        def fetch(url, token, body=None):
            calls.append(body)
            return payload

        with pytest.raises(RuntimeError):
            run(token="test", repo=REPOSITORY, ref="refs/heads/main",
                event="schedule", now=NOW, fetch=fetch)
        assert calls == [None]


@pytest.mark.parametrize(("regular", "proof", "proof_step", "expected"), [
    ([scan(conclusion="success") | {"updated_at": "2026-10-30T08:40:00Z"}], [], "", "healthy"),
    ([scan(hour=7, conclusion="success") | {"updated_at": "2026-10-30T07:40:00Z"}],
     [], "", "recovery_dispatched"),
    ([scan(hour=8, event="workflow_dispatch")], [], "", "already_retried"),
    ([], [scan(status="queued")], "", "running"),
    ([], [scan(conclusion="success") | {"id": 123, "updated_at": "2026-10-30T09:00:00Z"}],
     "success", "healthy"),
    ([], [scan(conclusion="success") | {"id": 123, "updated_at": "2026-10-30T09:00:00Z"}],
     "skipped", "recovery_dispatched"),
])
def test_scheduled_e2e_backstop_uses_90_minute_freshness(regular, proof, proof_step, expected):
    dispatches = []

    def fetch(url, token, body=None):
        if body is not None:
            dispatches.append((url, body))
            return None
        if "/actions/runs/" in url:
            assert url.endswith("/actions/runs/123/jobs")
            return {"jobs": [{"name": "scan-only", "steps": [
                {"name": "Refresh ATS records without outreach", "conclusion": proof_step},
            ]}]}
        return {"workflow_runs": proof if "ranking-proof" in url else regular}

    assert run(token="fixture", repo=REPOSITORY, ref="refs/heads/main", event="schedule",
               now=NOW, fetch=fetch, backstop=True) == expected
    if expected == "recovery_dispatched":
        assert len(dispatches) == 1
        assert dispatches[0][0].endswith("/actions/workflows/daily.yml/dispatches")
        assert dispatches[0][1] == b'{"ref":"main"}'
    else:
        assert not dispatches


def test_e2e_backstop_cannot_dispatch_from_manual_health_run():
    def no_fetch(*args, **kwargs):
        raise AssertionError("No GitHub API calls allowed before validating event")

    with pytest.raises(RuntimeError, match="requires its scheduled event"):
        run(token="fixture", repo=REPOSITORY, ref="refs/heads/main",
            event="workflow_dispatch", now=NOW, fetch=no_fetch, backstop=True)


@pytest.mark.parametrize(("same_head", "recent", "expected", "write_count"), [
    (False, False, "superseded_release", 0),
    (True, True, "healthy", 0),
    (True, False, "recovery_dispatched", 1),
])
def test_release_backstop_only_repairs_exact_main_when_stale(
        same_head, recent, expected, write_count):
    events = []
    head = "a" * 40

    def fetch(url, token, body=None):
        events.append((url, body))
        if url.endswith("/commits/main"):
            return {"sha": head if same_head else "b" * 40}
        if body is not None:
            assert url.endswith("/actions/workflows/daily.yml/dispatches")
            assert body == b'{"ref":"main"}'
            return None
        if recent and "/daily.yml/" in url:
            return {"workflow_runs": [scan(conclusion="success") | {
                "updated_at": "2026-10-30T09:40:00Z",
            }]}
        return {"workflow_runs": []}

    assert run(token="fixture", repo=REPOSITORY, ref="refs/heads/main", event="push",
               now=NOW, fetch=fetch, backstop=True, expected_sha=head) == expected
    assert sum(body is not None for _, body in events) == write_count
    if not same_head:
        assert len(events) == 1


@pytest.mark.parametrize(("backstop", "expected_sha"), [
    (False, "a" * 40),
    (True, None),
    (True, "not-an-exact-sha"),
])
def test_unbound_or_regular_push_cannot_access_workflow_history(backstop, expected_sha):
    def no_fetch(*args, **kwargs):
        raise AssertionError("Push context must be authenticated first")

    with pytest.raises(RuntimeError):
        run(token="fixture", repo=REPOSITORY, ref="refs/heads/main", event="push",
            now=NOW, fetch=no_fetch, backstop=backstop, expected_sha=expected_sha)


@pytest.mark.parametrize(("created_at", "updated_at", "conclusion", "expected"), [
    ("05:59:30", "06:02:09", "success", "dispatch"),
    ("05:40:00", "05:58:00", "success", "dispatch"),
    ("05:59:30", "06:02:09", "failure", "dispatch"),
    ("05:59:30", "06:30:00", "success", "dispatch"),
    ("05:59:30", "invalid", "success", "dispatch"),
])
def test_guard_does_not_count_previous_hour_scan_as_current(created_at, updated_at,
                                                           conclusion, expected):
    now = datetime(2026, 12, 13, 6, 10, tzinfo=timezone.utc)
    history = [scan(conclusion=conclusion) | {
        "created_at": "2026-12-13T" + created_at + "Z",
        "updated_at": "2026-12-13T" + updated_at + "Z",
    }]
    assert decision(history, now) == expected


@pytest.mark.parametrize("minute", [1, 20, 21, 44])
def test_delayed_scheduled_guard_cannot_dispatch_before_recovery_window(minute):
    # A delayed previous-hour :45/:55 tick may arrive just after the :57 Neon scan
    # completes in the new UTC hour. Never race the new hour's :21 primary.
    actual = datetime(2026, 12, 24, 12, minute, tzinfo=timezone.utc)
    calls = []

    def fetch(url, token, body=None):
        calls.append(body)
        return {"workflow_runs": []} if body is None else None

    result = run(token="fixture", repo=REPOSITORY, ref="refs/heads/main",
                 event="schedule", now=actual, fetch=fetch)
    assert result == "before_recovery_window"
    assert calls == []


@pytest.mark.parametrize("minute", [45, 55, 57, 59])
def test_scheduled_guard_retains_late_window_recovery(minute):
    actual = datetime(2026, 12, 24, 12, minute, tzinfo=timezone.utc)
    calls = []

    def fetch(url, token, body=None):
        calls.append(body)
        return {"workflow_runs": []} if body is None else None

    assert run(token="fixture", repo=REPOSITORY, ref="refs/heads/main",
               event="schedule", now=actual, fetch=fetch) == "recovery_dispatched"
    assert sum(body is not None for body in calls) == 1


@pytest.mark.parametrize(("event", "backstop"), [
    ("workflow_dispatch", False),
    ("schedule", True),
])
def test_early_window_gate_preserves_explicit_guard_and_e2e_backstop(event, backstop):
    actual = datetime(2026, 12, 24, 12, 1, tzinfo=timezone.utc)
    calls = []

    def fetch(url, token, body=None):
        calls.append(body)
        return {"workflow_runs": []} if body is None else None

    assert run(token="fixture", repo=REPOSITORY, ref="refs/heads/main",
               event=event, now=actual, fetch=fetch,
               backstop=backstop) == "recovery_dispatched"
    assert sum(body is not None for body in calls) == 1
