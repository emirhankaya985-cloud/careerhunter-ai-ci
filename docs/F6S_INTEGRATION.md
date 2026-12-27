# F6S startup opportunity intake

CareerHunter stores F6S programs in the existing opportunities CRM, under IDs prefixed
with `f6s:`. They are kept separate from ATS jobs, job scoring, job closure logic,
email discovery, and application submission.

## Important source limitation

The F6S public pages returned an anti-bot challenge during integration checks.
F6S's current `robots.txt` disallows generic user agents from crawling the site.
CareerHunter therefore does not scrape F6S, impersonate a search crawler, bypass a
challenge, automate F6S sign-in, or submit applications. The F6S API exists, but
the public material inspected did not provide a verified program-list endpoint and
credentials available for this account. No undocumented endpoint or paid scraper
is assumed.

This first integration accepts a user-authorized F6S CSV/JSON export. If F6S grants
an API integration credential and provides the current Programs API contract, a
native API source can be added without changing the opportunity storage model.

## Import

Supported formats:
- CSV with columns such as `name/title`, `organization`, `url/program_url`,
  `deadline/application_deadline`, `funding/investment_amount`, `equity`,
  `eligible_countries`, `program_type`, `apply_url`, `stage`, and `sector`.
- JSON list, or an object containing `programs`, `results`, or `items`.

Run:

```bash
python -m careerhunter f6s import --file path/to/f6s-programs.csv
python -m careerhunter f6s list --limit 100
```

Only HTTPS URLs hosted on `f6s.com` or `www.f6s.com` are accepted as canonical
program links. Expired dated programs are skipped. Records are deduplicated by
canonical F6S URL. Re-imports update the same CRM record.

## Eligibility and safety

Importing a record does not prove that Türkiye is eligible, that an individual
student may apply, that a legal entity is unnecessary, or that funding is
non-dilutive. Missing or ambiguous fields remain explicitly unverified. Confirm
the program's current official rules before applying. No application is submitted
and no outbound email is sent by this module.

## Automation status

The existing hourly ATS workflow is unchanged. F6S imports are immediately
available in the same persistent opportunities database, but this initial
connector does not claim autonomous hourly F6S discovery. That requires an
official API/feed contract and credentials from F6S, or a user-authorized export
delivery mechanism.
