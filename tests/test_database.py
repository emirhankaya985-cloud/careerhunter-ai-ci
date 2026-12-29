import os
from datetime import timedelta

import pytest
from sqlalchemy import event

from careerhunter.database import DatabaseRepository, SQLiteRepository, import_legacy_sqlite
from careerhunter.models import CompanySignal, Contact, FollowUp, Interaction, Opportunity
from careerhunter.models import Job, RunStats, utc_now


def job(job_id="1"):
    return Job(job_id=job_id, source="greenhouse", company="Acme", title="Python Dev", job_url=f"https://boards.greenhouse.io/acme/jobs/{job_id}", source_url="https://boards-api.greenhouse.io/v1/boards/acme/jobs")


def test_dedup_and_close(tmp_path):
    repo = SQLiteRepository(tmp_path / "test.db")
    assert repo.upsert_jobs([job()]) == 1
    assert repo.upsert_jobs([job()]) == 0
    assert len(repo.list_jobs()) == 1
    assert repo.mark_closed("greenhouse", "Acme", set()) == 1
    assert repo.list_jobs() == []
    assert repo.list_jobs(active_only=False)[0].status == "closed"


def test_closure_reads_payload_only_for_missing_jobs(tmp_path):
    repo = SQLiteRepository(tmp_path / "closure-egress.db")
    repo.upsert_jobs([
        job("keep").model_copy(update={"description": "large description" * 1000}),
        job("close"),
        job("other-company").model_copy(update={"company": "Other"}),
        job("other-source").model_copy(update={"source": "lever"}),
    ])
    selects = []

    def record_selects(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("SELECT"):
            selects.append((statement.lower(), parameters))

    event.listen(repo.engine, "before_cursor_execute", record_selects)
    try:
        assert repo.mark_closed("greenhouse", "Acme", {"keep", "close"}) == 0
        assert len(selects) == 1
        assert "payload" not in selects[0][0]
        selects.clear()
        assert repo.mark_closed("greenhouse", "Acme", {"keep"}) == 1
        payload_selects = [entry for entry in selects if "payload" in entry[0]]
        assert len(payload_selects) == 1
        assert "close" in payload_selects[0][1]
        assert "keep" not in payload_selects[0][1]
    finally:
        event.remove(repo.engine, "before_cursor_execute", record_selects)
    assert repo.get_job("greenhouse", "close").status == "closed"
    assert repo.get_job("greenhouse", "keep").status != "closed"
    assert repo.get_job("greenhouse", "other-company").status != "closed"
    assert repo.get_job("lever", "other-source").status != "closed"


@pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="TEST_DATABASE_URL not configured")
def test_postgresql_closure_reads_payload_only_for_missing_jobs():
    repo = DatabaseRepository(os.environ["TEST_DATABASE_URL"])
    company = "Closure Egress Integration"
    keep = job("postgres-closure-keep").model_copy(update={"company": company})
    close = job("postgres-closure-close").model_copy(update={"company": company})
    repo.upsert_jobs([keep, close])
    assert repo.mark_closed("greenhouse", company, {keep.job_id, close.job_id}) == 0
    assert repo.mark_closed("greenhouse", company, {keep.job_id}) == 1
    assert repo.get_job("greenhouse", keep.job_id).status != "closed"
    assert repo.get_job("greenhouse", close.job_id).status == "closed"


def test_recent_new_jobs_use_source_and_job_id_key(tmp_path):
    repo = SQLiteRepository(tmp_path / "recent.db")
    first = job("same")
    second = job("same")
    assert repo.upsert_jobs([first, second]) == 1
    assert repo.count_new_jobs_since(utc_now() - timedelta(hours=24)) == 1


def test_aggregate_job_counts_cover_full_table(tmp_path):
    repo = SQLiteRepository(tmp_path / "aggregate.db")
    repo.upsert_jobs([job("us-1").model_copy(update={"location": "US"})])
    row = job("tr-1").model_copy(update={"location": "Istanbul, Türkiye"})
    repo.upsert_jobs([row])
    counts = repo.aggregate_job_counts(utc_now() - timedelta(hours=24))
    assert counts["total"] == 2
    assert counts["new_24h"] == 2
    assert counts["country_us"] == 1
    assert counts["country_tr"] == 1


def test_country_new_counts_are_subset_of_totals(tmp_path):
    repo = SQLiteRepository(tmp_path / "country.db")
    item = job("country-1").model_copy(update={"location": "US"})
    repo.upsert_jobs([item])
    repo.upsert_country_assessment("greenhouse", "country-1", "United States", {
        "dimensions": {"physical_location": "mentioned", "remote_from_turkey": "unknown"}
    })
    counts = repo.aggregate_country_counts(utc_now() - timedelta(hours=24))
    assert 0 <= counts["United States"]["new_24h"] <= counts["United States"]["total"]



def test_country_scopes_use_full_database_and_same_new_subset(tmp_path):
    repo = SQLiteRepository(tmp_path / "scopes.db")
    old = utc_now() - timedelta(days=3)
    examples = [
        ("us", "US", "greenhouse", None),
        ("multi", "US / UK", "greenhouse", None),
        ("au", "Sydney, Australia", "greenhouse", None),
        ("old-us", "New York", "greenhouse", old),
        ("same", "UK", "greenhouse", None),
        ("same", "Australia", "lever", None),
        ("remote", "Remote - Worldwide", "greenhouse", None),
        ("body-only", "Remote", "greenhouse", None),
        ("tr", "Istanbul, Türkiye", "greenhouse", None),
    ]
    for identifier, location, source, seen_at in examples:
        item = job(identifier).model_copy(update={
            "source": source,
            "location": location,
            "description": "Work from USA and Türkiye" if identifier == "body-only" else "",
            "job_url": f"https://jobs.example/{source}/{identifier}",
            **({"first_seen_at": seen_at} if seen_at else {}),
        })
        repo.upsert_jobs([item])
    counts = repo.aggregate_country_counts(utc_now() - timedelta(days=1))
    assert counts == {
        "United States": {"total": 3, "new_24h": 2},
        "United Kingdom": {"total": 2, "new_24h": 2},
        "Australia": {"total": 2, "new_24h": 2},
        "Türkiye": {"total": 1, "new_24h": 1},
    }
    assert all(0 <= row["new_24h"] <= row["total"] for row in counts.values())
    assert repo.aggregate_job_counts(utc_now() - timedelta(days=1))["total"] == 9


def test_country_scopes_do_not_depend_on_persisted_assessments(tmp_path):
    repo = SQLiteRepository(tmp_path / "unassessed.db")
    repo.upsert_jobs([job("london").model_copy(update={"location": "London"})])
    assert repo.list_country_assessments() == []
    assert repo.aggregate_country_counts(utc_now() - timedelta(hours=24))[
        "United Kingdom"
    ] == {"total": 1, "new_24h": 1}


def test_large_job_upsert_uses_bounded_queries(tmp_path):
    repo = SQLiteRepository(tmp_path / "bulk.db")
    records = [job(f"bulk-{index}") for index in range(250)]
    calls = []

    def count_queries(conn, cursor, statement, parameters, context, executemany):
        calls.append(statement)

    event.listen(repo.engine, "before_cursor_execute", count_queries)
    try:
        assert repo.upsert_jobs(records) == 250
        first_queries = len(calls)
        calls.clear()
        assert repo.upsert_jobs(records) == 0
        second_queries = len(calls)
    finally:
        event.remove(repo.engine, "before_cursor_execute", count_queries)

    assert first_queries <= 6
    assert second_queries <= 6
    assert repo.aggregate_job_counts(utc_now() - timedelta(hours=24))["total"] == 250
    assert all(item.status == "seen" for item in repo.list_jobs(active_only=False, limit=250))


def test_bulk_upsert_deduplicates_scan_and_preserves_first_seen(tmp_path):
    repo = SQLiteRepository(tmp_path / "bulk-duplicate.db")
    original = job("same")
    assert repo.upsert_jobs([original]) == 1
    first = repo.list_jobs()[0].first_seen_at
    repeated = job("same")
    repeated.title = "Revised title"
    assert repo.upsert_jobs([repeated, repeated.model_copy()]) == 0
    stored = repo.list_jobs()[0]
    assert stored.title == "Revised title"
    assert stored.first_seen_at == first


def test_run_usage_is_persisted(tmp_path):
    repo = SQLiteRepository(tmp_path / "test.db")
    stats = RunStats(slot="jobs", started_at=utc_now(), status="success", llm_calls=1, llm_tokens=123)
    repo.record_run(stats)
    row = repo.latest_run()
    assert row["llm_calls"] == 1
    assert row["llm_tokens"] == 123


@pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="TEST_DATABASE_URL not configured")
def test_postgresql_batched_upsert_preserves_first_seen():
    # TEST_DATABASE_URL must be an isolated disposable test PostgreSQL database.
    repo = DatabaseRepository(os.environ["TEST_DATABASE_URL"])
    repo.clear_all()
    items = [job(f"postgres-batch-{index}") for index in range(135)]
    assert repo.upsert_jobs(items) == 135
    stored_first = {item.job_id: item.first_seen_at for item in
                    repo.list_jobs(active_only=False, limit=200)}
    assert repo.upsert_jobs(items) == 0
    stored_after = {item.job_id: item for item in
                    repo.list_jobs(active_only=False, limit=200)}
    assert len(stored_after) == 135
    assert all(row.status == "seen" for row in stored_after.values())
    assert all(row.first_seen_at == stored_first[id] for id, row in stored_after.items())


def test_independent_repository_instances_preserve_and_update_jobs(tmp_path):
    path = tmp_path / "persistent.db"
    first = SQLiteRepository(path)
    assert first.upsert_jobs([job()]) == 1

    changed = job()
    changed.title = "Python Platform Developer"
    second = SQLiteRepository(path)
    assert second.upsert_jobs([changed]) == 0
    stored = second.list_jobs()[0]
    assert stored.title == "Python Platform Developer"
    assert stored.status == "seen"


def test_legacy_sqlite_import_is_idempotent(tmp_path):
    legacy = SQLiteRepository(tmp_path / "legacy.db")
    legacy.upsert_jobs([job("legacy-1")])
    target = SQLiteRepository(tmp_path / "target.db")
    first = import_legacy_sqlite(legacy.path, target)
    second = import_legacy_sqlite(legacy.path, target)
    assert first == {"jobs_read": 1, "jobs_new": 1, "contacts_read": 0}
    assert second == {"jobs_read": 1, "jobs_new": 0, "contacts_read": 0}
    assert len(target.list_jobs()) == 1


def test_company_signal_upsert_is_deduplicated(tmp_path):
    repo = SQLiteRepository(tmp_path / "signals.db")
    signal = CompanySignal(
        company_id="acme", company="Acme", signal_type="hiring_activity",
        claim="Observed one listing", evidence_urls=[job().job_url], evidence_count=1,
    )
    repo.upsert_company_signal(signal)
    repo.upsert_company_signal(signal.model_copy(update={"claim": "Observed two listings"}))
    stored = repo.list_company_signals()
    assert len(stored) == 1
    assert stored[0].claim == "Observed two listings"


def test_crm_records_are_persistent_and_idempotent(tmp_path):
    repo = SQLiteRepository(tmp_path / "crm.db")
    opportunity = Opportunity(opportunity_id="opp-1", title="Data Intern", company="Acme")
    repo.upsert_opportunity(opportunity)
    repo.upsert_opportunity(opportunity.model_copy(update={"status": "reviewed"}))
    assert len(repo.list_opportunities()) == 1
    assert repo.list_opportunities()[0].status == "reviewed"

    interaction = Interaction(interaction_id="int-1", person_id="p-1", interaction_type="message")
    repo.record_interaction(interaction)
    repo.record_interaction(interaction)
    assert len(repo.list_interactions(person_id="p-1")) == 1

    followup = FollowUp(followup_id="fu-1", person_id="p-1", due_at=utc_now(), note="Check reply")
    repo.upsert_followup(followup)
    assert len(repo.list_followups(pending_only=True)) == 1
    assert repo.update_followup_status("fu-1", "completed").status == "completed"
    assert not repo.list_followups(pending_only=True)


def test_assessments_and_critics_are_persistent_and_idempotent(tmp_path):
    repo = SQLiteRepository(tmp_path / "evidence.db")
    payload = {"status": "needs_review", "confidence": "medium", "evidence": ["remote - us"]}
    repo.upsert_country_assessment("greenhouse", "job-1", "United States", payload)
    repo.upsert_country_assessment("greenhouse", "job-1", "United States", {**payload, "confidence": "high"})
    rows = repo.list_country_assessments("job-1")
    assert len(rows) == 1
    assert rows[0]["payload"] and "high" in rows[0]["payload"]
    repo.upsert_critic_result("p-1", {"ok": True, "issues": []})
    repo.upsert_critic_result("p-1", {"ok": False, "issues": ["too long"]})
    assert len(repo.list_critic_results()) == 1
    assert "too long" in repo.list_critic_results()[0]["payload"]


def test_contact_refresh_preserves_manual_history(tmp_path):
    repo = SQLiteRepository(tmp_path / "contacts.db")
    original = Contact(person_id="p-1", name="A", company="Acme", role="Engineer", category="employee",
                       status="contacted_manually", notes="sent email")
    repo.upsert_contact(original)
    refreshed = original.model_copy(update={"status": "research_needed", "notes": None, "role": "Senior Engineer"})
    repo.upsert_contact(refreshed)
    stored = repo.list_contacts()[0]
    assert stored.status == "contacted_manually"
    assert stored.notes == "sent email"
    assert stored.role == "Senior Engineer"


@pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="TEST_DATABASE_URL not configured")
def test_postgresql_round_trip():
    repo = DatabaseRepository(os.environ["TEST_DATABASE_URL"])
    repo.clear_all()
    assert repo.upsert_jobs([job("postgres-round-trip")]) == 1
    assert repo.upsert_jobs([job("postgres-round-trip")]) == 0
    assert repo.list_jobs()[0].job_id == "postgres-round-trip"
    history, active = repo.assistant_jobs(1)
    assert [j.job_id for j in history] == [j.job_id for j in active] == ["postgres-round-trip"]



@pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="TEST_DATABASE_URL not configured")
def test_postgresql_hourly_scan_gate_excludes_overlap_and_completed_hour():
    from careerhunter.orchestrator import postgres_scan_gate

    repo = DatabaseRepository(os.environ["TEST_DATABASE_URL"])
    other = DatabaseRepository(os.environ["TEST_DATABASE_URL"])
    repo.clear_all()
    hour = utc_now().replace(minute=0, second=0, microsecond=0)
    now = hour + timedelta(minutes=25)
    with postgres_scan_gate(repo, now) as allowed:
        assert allowed
        with postgres_scan_gate(other, now) as duplicate:
            assert not duplicate
        repo.record_run(RunStats(slot="jobs", started_at=hour + timedelta(minutes=21),
                                 finished_at=now, status="success"))
    with postgres_scan_gate(other, now) as duplicate:
        assert not duplicate
    with postgres_scan_gate(other, now + timedelta(hours=1)) as next_hour:
        assert next_hour
    repo.engine.dispose()
    other.engine.dispose()


@pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="TEST_DATABASE_URL not configured")
def test_postgresql_hourly_scan_gate_allows_retry_after_failure_and_cross_hour_receipt():
    from careerhunter.orchestrator import postgres_scan_gate

    repo = DatabaseRepository(os.environ["TEST_DATABASE_URL"])
    repo.clear_all()
    hour = utc_now().replace(minute=0, second=0, microsecond=0)
    now = hour + timedelta(minutes=25)
    repo.record_run(RunStats(slot="jobs", started_at=hour,
                             finished_at=hour + timedelta(minutes=5), status="failed"))
    with postgres_scan_gate(repo, now) as retry:
        assert retry
    repo.record_run(RunStats(slot="jobs", started_at=hour - timedelta(minutes=2),
                             finished_at=hour + timedelta(minutes=2), status="success"))
    with postgres_scan_gate(repo, now) as new_hour:
        assert new_hour
    repo.engine.dispose()


def _public_notice_fixture(repo):
    from uuid import uuid4
    now = utc_now()
    code = uuid4().hex
    item = Opportunity(opportunity_id="public-notice:" + code, title="Civil student fixture",
                       company="Fixture", job_url=f"https://example.test/{code}",
                       notes="Son başvuru: 2099-01-01", updated_at=now)
    assert repo.upsert_public_notice(item) == 1
    refreshed = item.model_copy(update={"updated_at": now + timedelta(minutes=1)})
    assert repo.upsert_public_notice(refreshed) == 0
    stored = repo.get_opportunity(item.opportunity_id)
    assert stored is not None
    assert stored.updated_at == refreshed.updated_at
    assert all(x.opportunity_id != item.opportunity_id for x in repo.list_opportunities())


def test_public_notice_unknown_cursor_rowcount_is_not_receipt(tmp_path, monkeypatch):
    from sqlalchemy.engine import CursorResult
    repo = SQLiteRepository(tmp_path / "notice-rowcount.db")
    # SQLAlchemy documents rowcount=-1 as unknown when a driver does not
    # supply a usable rowcount. It must not be interpreted as an insert.
    monkeypatch.setattr(CursorResult, "rowcount", property(lambda self: -1))
    _public_notice_fixture(repo)
    repo.engine.dispose()


@pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="TEST_DATABASE_URL not configured")
def test_postgresql_public_notice_insert_and_refresh_receipts():
    # Existing disposable CI PostgreSQL, never production.
    repo = DatabaseRepository(os.environ["TEST_DATABASE_URL"])
    _public_notice_fixture(repo)
    repo.engine.dispose()



@pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="TEST_DATABASE_URL not configured")
def test_postgresql_private_candidate_patch_migration(monkeypatch):
    import json
    from pathlib import Path

    from sqlalchemy import create_engine, text

    from careerhunter.personal_profile import load_match_profile

    engine = create_engine(os.environ["TEST_DATABASE_URL"])
    if engine.url.database != "careerhunter_ci":
        engine.dispose()
        pytest.skip("Migration fixture requires the disposable CI database")
    migration = (
        Path(__file__).resolve().parents[1] / "docs/migrations/005_candidate_profile_patch.sql"
    ).read_text(encoding="utf-8")
    monkeypatch.setenv("CAREERHUNTER_PROFILE_JSON", json.dumps({
        "skills": ["Python"], "target_roles": ["Junior Software Engineer"],
    }))
    try:
        with engine.begin() as conn:
            for statement in migration.split(";"):
                if statement.strip():
                    conn.execute(text(statement))
            conn.execute(text(
                "INSERT INTO public.careerhunter_candidate_profile_patch (id, patch_json) "
                "VALUES (1, :patch) ON CONFLICT (id) DO UPDATE SET patch_json=excluded.patch_json"
            ), {"patch": json.dumps({"add": {"skills": ["SQL"]}})})
        assert load_match_profile(engine)["skills"] == ["Python", "SQL"]
    finally:
        engine.dispose()


@pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="TEST_DATABASE_URL not configured")
def test_postgresql_owner_digest_projects_only_selection_fields(monkeypatch):
    """Exercise the real digest query against temporary tables, never production."""
    import json
    from datetime import datetime, timezone
    from urllib.parse import urlsplit

    import psycopg

    from careerhunter import webhook_digest as digest

    dsn = os.environ["TEST_DATABASE_URL"].replace("postgresql+psycopg://", "postgresql://", 1)
    target = urlsplit(dsn)
    if target.hostname not in {"localhost", "127.0.0.1", "::1"} or target.path != "/careerhunter_ci":
        pytest.skip("Digest projection fixture requires the disposable CI database")

    objects = [
        {"fit_score": 92, "match_score": 99, "company": "A", "title": "first duplicate",
         "job_url": "https://example.invalid/duplicate"},
        {"fit_score": 99, "company": "A", "title": "later duplicate",
         "job_url": "https://example.invalid/duplicate"},
        {"fit_score": 0, "match_score": "94", "company": "B", "title": "fallback score"},
        {"fit_score": False, "score": "89", "company": None, "title": "no URL"},
        {"score": "89", "title": "no URL"},
        {"fit_score": "invalid", "match_score": 100, "company": "C", "title": "invalid score"},
        {"score": 88, "company": "D", "title": "previously sent",
         "job_url": "https://example.invalid/sent"},
        {"fit_score": None, "match_score": "", "score": 91, "job_url": "",
         "company": {"z": 1, "a": 2}, "title": ["ordered", 3]},
        {},
    ]
    # Deliberately large irrelevant content with UTF-8; the wire row should not contain it.
    objects += [{"score": 12, "company": "Fixture", "title": str(i)} for i in range(24)]
    object_rows = [
        json.dumps({**item, "description": "uzun ilan içeriği " * 800},
                   ensure_ascii=False)
        for item in objects
    ]
    # Duplicate top-level key, numeric lexical type and nested order are intentional.
    object_rows.append(
        '{"score":86,"score":96,"company":{"z":1,"a":2},"title":1e3}'
    )
    # Non-standard JSON accepted by Python or PostgreSQL-incompatible Unicode must
    # retain the original value rather than silently change behavior.
    legacy_objects = [
        '{"score":90,"company":"Legacy","title":"Odd JSON","unused":NaN}',
        r'{"score":93,"company":"Legacy\u0000","title":"Odd Unicode"}',
    ]
    scalars = ["null", "42", '"legacy string"', "[]"]
    original = object_rows + legacy_objects + scalars
    sent_key = digest.job_dedup_key(objects[6])
    captured = {}
    original_select = digest.select_candidates

    def capture_candidates(payloads, sent_keys, remaining_quota, min_score):
        captured.update(payloads=payloads, sent_keys=sent_keys,
                        remaining_quota=remaining_quota, min_score=min_score)
        # Prevent actual delivery; compare the real selection below using the captured rows.
        return []

    def no_delivery(*args, **kwargs):
        pytest.fail("No outbound webhook permitted in the projection test")

    conn = psycopg.connect(dsn)
    try:
        with conn.cursor() as cur:
            cur.execute("CREATE TEMP TABLE jobs (payload text NOT NULL)")
            cur.execute(
                "CREATE TEMP TABLE runs (slot text, started_at text, jobs_processed integer, "
                "status text, error text)"
            )
            cur.executemany("INSERT INTO jobs (payload) VALUES (%s)",
                            [(raw,) for raw in original])
            cur.execute(
                "INSERT INTO runs VALUES (%s, %s, %s, %s, %s)",
                ("owner_webhook_digest", datetime.now(timezone.utc).isoformat(),
                 1, "sent", json.dumps({"sent_keys": [sent_key]})),
            )
        monkeypatch.setattr(psycopg, "connect", lambda *_args, **_kwargs: conn)
        monkeypatch.setattr(digest, "select_candidates", capture_candidates)
        monkeypatch.setattr(digest, "post_with_retry", no_delivery)
        monkeypatch.setenv("DATABASE_URL", dsn)
        monkeypatch.setenv("GMAIL_WEBHOOK_URL", "https://example.invalid/never-called")
        monkeypatch.setenv("CAREERHUNTER_GMAIL_SELF_TEST_ACCOUNT", "owner@example.invalid")
        assert digest.run_digest() == {"status": "no_new_matches", "sent_today": 1,
                                       "sent_now": 0}
    finally:
        conn.close()

    projected = captured["payloads"]
    assert len(projected) == len(original)
    original_bytes = sum(len(raw.encode("utf-8")) for raw in original)
    projected_bytes = sum(len(raw.encode("utf-8")) for raw in projected)
    assert projected_bytes * 20 < original_bytes, (
        f"synthetic payload bytes: original={original_bytes}, projected={projected_bytes}"
    )
    fields = {"job_url", "company", "title", "fit_score", "match_score", "score"}
    assert [json.loads(raw) for raw in projected[:len(object_rows)]] == [
        {name: value for name, value in json.loads(raw).items() if name in fields}
        for raw in object_rows
    ]
    assert projected[len(object_rows):] == legacy_objects + scalars
    assert captured["sent_keys"] == {sent_key}
    assert captured["remaining_quota"] == 4
    assert captured["min_score"] == 85.0
    for threshold in [0.0, 85.0, 90.0, 95.0, 100.0]:
        for quota in [0, 1, 4, 100]:
            assert original_select(projected[:-len(scalars)], {sent_key}, quota, threshold) == (
                original_select(original[:-len(scalars)], {sent_key}, quota, threshold)
            )


def test_assistant_jobs_share_one_query_and_keep_older_open_positions(tmp_path):
    repo = SQLiteRepository(tmp_path / "assistant.db")
    now = utc_now()
    items = [job(str(i)) for i in range(5)]
    for i, item in enumerate(items):
        item.last_verified_at = now - timedelta(hours=i)
    repo.upsert_jobs(items)
    repo.mark_closed("greenhouse", "Acme", {"1", "2", "3", "4"})
    statements = []
    event.listen(repo.engine, "before_cursor_execute",
                 lambda conn, cursor, sql, *args: statements.append(sql))
    history, active = repo.assistant_jobs(3)
    assert len(statements) == 1
    assert [j.job_id for j in history] == ["0", "1", "2"]
    assert [j.job_id for j in active] == ["1", "2", "3"]
    assert history[1] is not active[0]
    assert repo.assistant_jobs(0) == ([], [])
