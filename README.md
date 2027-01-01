# CareerHunter AI — Public CI

Sanitized source and automated tests copied from the private AFK repository with a new
Git history. No private contacts, credentials, or production exports belong in GitHub.

## Operations

[Hourly collection](https://github.com/emirhankaya985-cloud/careerhunter-ai-ci/actions/workflows/daily.yml) runs at minute 21 UTC.
GitHub Actions connects directly to Neon PostgreSQL using DATABASE_URL.
[Recovery](https://github.com/emirhankaya985-cloud/careerhunter-ai-ci/actions/workflows/daily-recovery.yml) checks for missed scans.
Telegram digests link directly to public job listings. Employer outreach is separate.

[Database health](https://github.com/emirhankaya985-cloud/careerhunter-ai-ci/actions/workflows/storage-check.yml) reports connection status,
storage budget band and whether a successful scan processed listings in the last
four hours. It runs daily at 09:21 UTC and on manual dispatch. Public summaries
exclude applicant information and job details.

The legacy Render viewer is optional. Its smoke test is manual only.
The collector and health report work while the viewer is offline.

## Tests

```bash
python -m pip install -e '.[dev]'
ruff check .
pytest -q
```

## Remaining configuration and limits

The example `config/profile.yaml` is **not** a user's private career profile.
Customize it privately to obtain meaningful personal match scores. Keep credentials and private
profile information out of the repository. Check compute and transfer separately
in Neon, as database size alone cannot measure either.

## CareerHunter v2 (in-progress, not deployed)

This branch adds a **local-only owner workflow** on top of the existing ATS
collector, matching engine, Telegram digest, and private dashboard:

- Optional owner-triggered exact-link check on a configured employer-owned careers\n  page can elevate a specific posting to EMPLOYER_CONFIRMED.\n- Successful configured ATS fetch marks the job `ATS_LISTED` (one source, no
  independent employer-site verification). Optional rechecks distinguish
  source outages from absent listings.
- `python -m careerhunter.v2_workflow --db <EXISTING_LOCAL_SQLITE> verify ...`
  persists conservative source evidence without falsely closing jobs.
- `... cv ...` drafts a job-specific factual Markdown CV using a PRIVATE
  JSON profile and writes it outside this public repository.
- `... track --status applied --confirm-manual-event` only records a
  manually completed application, stores the CV fingerprint and creates a
  single seven-day follow-up; it NEVER sends an application or message.
- The private read-only dashboard gains a job verification label and an
  applications/follow-ups page after the corresponding code is deployed.

Runbook: [V2 owner operations](docs/V2_OPERATOR_RUNBOOK.md).

**Not production-complete:** Gmail read integration, LinkedIn browser work,
application submission, DOCX/PDF exports, independently verified employer
career-site corroboration, and live persistent CRM writes are NOT implemented
by this branch. Production requires an explicitly approved merge/deployment
plus the expiring free-Postgres migration review. Existing scan schedule is
unchanged.


### Automation additions pending production deployment

- Optional bounded offline recruitment email review and read-only Gmail OAuth
  API scanner; never sends, modifies, or exposes email content. Gmail OAuth is
  not configured or live-verified.
- Optional daily OIDC-protected application followup digest for private Telegram.
- Opt-in `.github/workflows/gmail-review.yml` and
  `.github/workflows/followup-reminder.yml`; first schedule and actual
  private Telegram delivery must be proven *after* merge and Render deployment.

See [v2 operator guide](docs/V2_OPERATOR_RUNBOOK.md). All optional runtime
secrets belong in Render environment and must never be committed.


## F6S startup opportunities

CareerHunter can import user-authorized F6S program exports into the persistent
opportunities CRM without mixing them with ATS jobs:

```bash
python -m careerhunter f6s import --file path/to/f6s-programs.csv
python -m careerhunter f6s list --limit 100
```

F6S programs are deduplicated under `f6s:` IDs. Expired dated listings are
skipped; Türkiye eligibility, company requirements and funding/equity terms
remain unverified until checked against the program rules. The importer does
not scrape F6S, bypass its anti-bot controls, sign in, or submit applications.
The current hourly ATS workflow is unchanged. See
[docs/F6S_INTEGRATION.md](docs/F6S_INTEGRATION.md) for the source limitation,
accepted fields and import contract.
