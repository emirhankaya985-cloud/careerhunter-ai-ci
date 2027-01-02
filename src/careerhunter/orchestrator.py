from __future__ import annotations

import os
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import text

from .agents.job_hunter import SOURCE_CLASSES
from .automatic_outreach import run_auto_outreach
from .agents.ai_job_matcher import AIJobMatcher
from .agents.job_matcher import RuleBasedMatcher
from .config import load_yaml, project_path
from .country_rotation import (
    COUNTRIES, country_batch, discovery_companies, location_countries, rotation_report,
)
from .personal_profile import load_match_profile
from .database import DatabaseRepository, create_repository
from .intelligence.company import build_company_signals
from .models import RunStats, utc_now
from .sources.civil_catalog import civil_candidate, rotating_catalog
from .verification import attest_collected
from .llm.provider import create_provider
from .reporting.daily import render_jobs, write_report


@contextmanager
def postgres_scan_gate(repo, now):
    """One shared, transaction-scoped lock and one successful scan per UTC hour."""
    hour = now.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
    with repo.engine.begin() as connection:
        # A bounded lock transaction spans the scan and its durable receipt.
        # The transaction-scoped advisory lock also works with transaction pooling.
        connection.execute(text("SET LOCAL idle_in_transaction_session_timeout = '40min'"))
        acquired = connection.execute(
            text("SELECT pg_try_advisory_xact_lock(1431811304, 21)")
        ).scalar_one()
        if not acquired:
            yield False
            return
        complete = connection.execute(text("""
            SELECT EXISTS (
                SELECT 1 FROM runs WHERE slot = 'jobs' AND status = 'success'
                AND CAST(started_at AS timestamptz) >= :hour
                AND CAST(finished_at AS timestamptz) <= :now
            )
        """), {"hour": hour, "now": now}).scalar_one()
        yield not complete


class Orchestrator:
    def __init__(self, db_path: Path | None = None, repo: DatabaseRepository | None = None):
        default_path = db_path or os.getenv(
            "CAREERHUNTER_DB", project_path("data", "careerhunter.db")
        )
        self.repo = repo or create_repository(default_path)

    def run(self, slot: str, dry_run: bool = False) -> tuple[RunStats, Path | None]:
        stats = RunStats(slot=slot, started_at=utc_now())
        report_path = None
        gate = (
            postgres_scan_gate(self.repo, stats.started_at)
            if slot == "jobs" and not dry_run
            and isinstance(self.repo, DatabaseRepository)
            and self.repo.engine.dialect.name == "postgresql"
            else nullcontext(True)
        )
        with gate as allowed:
            if not allowed:
                # Do not create a false success receipt or repeat source requests.
                stats.status = "skipped"
                stats.finished_at = utc_now()
                return stats, None
            try:
                if slot != "jobs":
                    raise ValueError("CareerHunter supports job and internship scanning only")
                stats, report_path = self._jobs(stats, dry_run)
                stats.status = "success"
            except Exception as exc:
                stats.status = "failed"
                stats.error = f"{type(exc).__name__}: {exc}"
                raise
            finally:
                stats.finished_at = utc_now()
                if not dry_run:
                    self.repo.record_run(stats)
        return stats, report_path

    def _jobs(self, stats: RunStats, dry_run: bool) -> tuple[RunStats, Path]:
        source_cfg = load_yaml("sources.yaml")
        all_companies = load_yaml("companies.yaml").get("companies", [])
        companies = rotating_catalog(all_companies, stats.started_at)
        # Existing sources remain enabled. Full snapshots preserve closure safety.
        known = {c["name"] for c in all_companies}
        companies = companies + [c for c in discovery_companies(stats.started_at)
                                 if c["name"] not in known]
        profile = load_match_profile(
            self.repo.engine if isinstance(self.repo, DatabaseRepository) else None
        )
        profile = dict(profile)
        batch = tuple(dict.fromkeys(("TR", *country_batch(stats.started_at))))
        focus = set(batch)
        profile["target_countries"] = [COUNTRIES[code][0] for code in batch]
        matcher = RuleBasedMatcher(profile, load_yaml("keywords.yaml"), prioritize_turkiye=True)
        jobs = []
        errors = []
        attempted = successful = 0
        for company in companies:
            for source_name, source_cls in SOURCE_CLASSES.items():
                slug = company.get(source_name)
                if not slug:
                    continue
                source = source_cls(timeout=source_cfg.get("timeout_seconds", 20),
                                    retries=source_cfg.get("max_retries", 3),
                                    user_agent=source_cfg.get("user_agent", "CareerHunterAI/0.1"))
                partial = bool(getattr(source, "partial_snapshot", False))
                if not partial:
                    attempted += 1
                try:
                    snapshot = source.fetch(company["name"], slug)
                    found = [matcher.score(attest_collected(job))
                             for job in snapshot
                             if not company.get("civil_filter") or civil_candidate(job)]
                    jobs.extend(found)
                    if not dry_run:
                        stats.jobs_new += self.repo.upsert_jobs(found)
                        # Filtered partial sources never infer closure. For full
                        # snapshots, use every returned ID, not just shortlisted jobs.
                        if not partial:
                            stats.jobs_closed += self.repo.mark_closed(
                                source_name, company["name"], {j.job_id for j in snapshot}
                            )
                        # Official Turkey boards moved from unrelated Greenhouse
                        # tenants to Lever. Retire *only* the provably misattributed
                        # old rows and only after that replacement Lever board
                        # returned a successful source response.
                        corrected = {"Insider": "insiderone", "Peak": "peakgames"}
                        if (source_name == "lever"
                                and corrected.get(company["name"]) == slug):
                            stats.jobs_closed += self.repo.quarantine_legacy_board_mismatch(
                                company["name"]
                            )
                    if not partial:
                        successful += 1
                except Exception as exc:
                    errors.append(f"{company['name']}/{source_name}: {exc}")
        if attempted == 0:
            raise RuntimeError('No ATS job sources configured; refusing empty success')
        if successful == 0:
            raise RuntimeError(f'All {attempted} ATS job sources failed; refusing false success')
        # Discovery is partial. Never infer closures or rescue an all-ATS failure.
        if not dry_run and os.getenv("GITHUB_EVENT_NAME") == "schedule" and os.getenv("GITHUB_ACTIONS") == "true":
            from .unemployment_center import discover
            try:
                extra, metrics = discover(all_companies + companies, jobs, stats.started_at.hour)
                scored = [matcher.score(attest_collected(j)) for j in extra]
                added = self.repo.upsert_jobs(scored) if scored else 0
                stats.jobs_new += added
                jobs.extend(scored)
                print(f"Unemployment Center: {metrics}, new={added}")
                if metrics["failures"]:
                    errors.append("Unemployment Center: partial discovery")
            except Exception as exc:
                print(f"Unemployment Center: failed ({type(exc).__name__})")
                errors.append("Unemployment Center: discovery failed")
        # Shipped in Turkey is partial employer discovery only. Never use
        # aggregate listings as jobs, infer closures, or retry blocked access.
        if not dry_run and os.getenv("GITHUB_EVENT_NAME") == "schedule" and os.getenv("GITHUB_ACTIONS") == "true":
            from .shipped_in_turkey import discover as discover_shipped
            try:
                extra, metrics = discover_shipped(all_companies + companies, jobs, stats.started_at.hour)
                scored = [matcher.score(attest_collected(j)) for j in extra]
                added = self.repo.upsert_jobs(scored) if scored else 0
                stats.jobs_new += added
                jobs.extend(scored)
                print(f"Shipped in Turkey: {metrics}, new={added}")
                if metrics["failures"]:
                    errors.append("Shipped in Turkey: partial discovery")
            except Exception as exc:
                print(f"Shipped in Turkey: failed ({type(exc).__name__})")
                errors.append("Shipped in Turkey: discovery failed")
        # Public civilian announcements remain distinct from ATS jobs and
        # never enter score, LLM, email discovery, or manual applications.
        if (not dry_run and os.getenv("GITHUB_ACTIONS") == "true"
                and os.getenv("GITHUB_EVENT_NAME") in {"schedule", "workflow_dispatch"}):
            from .public_notices import scan_public_notices
            try:
                notices = scan_public_notices(self.repo, stats.started_at)
                print(f"Public notices: {notices}")
                if notices["failures"]:
                    errors.append("Public notices: partial source checks")
            except Exception as exc:
                print(f"Public notices: failed ({type(exc).__name__})")
                errors.append("Public notices: discovery failed")
        stats.jobs_processed = len(jobs)
        if errors:
            stats.error = f'{len(errors)} source errors (partial result): ' + '; '.join(errors)
        if not dry_run:
            for signal in build_company_signals(jobs):
                self.repo.upsert_company_signal(signal)
        provider = create_provider()
        if provider:
            ai_matcher = AIJobMatcher(provider, profile)
            candidates = sorted(
                (job for job in jobs if (job.match_score or 0) >= 65),
                key=lambda job: job.match_score or 0,
                reverse=True,
            )[:10]
            updated = []
            for job in candidates:
                ai_matcher.enrich(job)
                if job.match_method == "llm":
                    updated.append(job)
            if not dry_run and updated:
                self.repo.update_job_scores(updated)
            budget = getattr(provider, "budget", None)
            stats.llm_calls = budget.calls if budget else 0
            stats.llm_tokens = budget.tokens if budget else 0
            stats.llm_cost_usd = budget.cost_usd if budget else 0
        # Discover explicit ATS application addresses; never send outbound mail.
        outreach = run_auto_outreach(self.repo, jobs, dry_run=dry_run)
        print(f"Application contacts discovered: {outreach['discovered_contacts']}")
        if not dry_run:
            from .application_queue import enqueue
            added = enqueue(self.repo, jobs)
            print(f"Manual application backlog: {added} new records")
        # Focus affects the shortlist, never the full-board persistence/closure set.
        focused_jobs = [job for job in jobs
                        if location_countries(job.location) & focus
                        or (job.remote_type == "remote"
                            and not location_countries(job.location))]
        content = render_jobs(focused_jobs, stats)
        content += rotation_report(jobs, stats.started_at)
        if errors:
            content += "\n## Kaynak hataları\n\n" + "\n".join(f"- {e}" for e in errors) + "\n"
        timestamp = datetime.now(ZoneInfo("Europe/Istanbul")).strftime("%Y%m%d-%H%M%S")
        path = project_path("reports", f"jobs-{timestamp}.md")
        return stats, write_report(path, content)

