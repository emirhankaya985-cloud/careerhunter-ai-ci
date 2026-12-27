# Startup employer intelligence (Crunchbase + Türkiye sources)

This feature adds a conservative company-prospect research layer to CareerHunter.
It is separate from ATS job collection and does not create vacancies, change job
scores, trigger email, or submit applications.

## Cost and access boundary

- No paid Crunchbase API, paid MCP package, browser automation, scraping, or
  undocumented endpoint is used.
- Crunchbase Free allows limited search and limited MCP access; MCP data-token
  allowances and available fields depend on the account. MCP is a user-authorized
  interactive connection, not a free unlimited API for GitHub Actions.
- This repository does not embed or automate a Crunchbase MCP OAuth session.
- TRAI and Startups.watch are supported as authorized user-export/manual-entry
  sources. Startups.watch prohibits bulk extraction outside its permitted API/license.
- Import only company-level facts needed for internal prospect research. Do not
  import personal contact details, private emails, or raw profile dumps.

## CSV / JSON import

CSV columns:
company,source,source_url,website,careers_url,country,sectors,funding_date,
funding_stage,funding_amount,hiring_signals,notes

Source must be Crunchbase, TRAI, or Startups.watch. Source URL must be an HTTPS
profile/listing URL on the corresponding official host. Sectors and hiring signals
may be separated by semicolons. Funding dates use YYYY-MM-DD. JSON accepts a list
or an object containing companies, results, or items.

Template: data/startup_companies_template.csv

## Import and review

    python -m careerhunter startup import --file path/to/companies.csv
    python -m careerhunter startup list --limit 100

Imports go to data/startup_intelligence.db (local SQLite) by design. The command
does not use DATABASE_URL, Neon, Render, or the production ATS database.
The existing hourly schedule is unchanged. Imports are manual and on-demand.

## Scoring

Research-priority score (0–100), not hiring probability:
- Technical-sector relevance: 30
- Recent funding: up to 25 (date evidence required)
- Explicit hiring/careers evidence: 20
- Target-country footprint: up to 10
- Careers page supplied: 15

Missing evidence earns no points. A funding event is not proof of hiring.
Every imported item remains discovered and is labeled a potential employer,
not a verified vacancy. Manual review is required before contact or application.

## Sources and limitations

- Crunchbase: https://www.crunchbase.com/
- Crunchbase Free vs paid: https://support.crunchbase.com/hc/en-us/articles/360062989313-What-is-the-Difference-between-a-Free-Crunchbase-Account-and-Crunchbase-Paid-Subscriptions
- Crunchbase MCP licensing: https://about.crunchbase.com/products/crunchbase-mcp
- TRAI startup map: https://turkiye.ai/en/startups/
- Startups.watch FAQ/data-use rules: https://startups.watch/blog/sikca-sorulan-sorular/

The source-specific import is not an autonomous web crawler. Automated Crunchbase
API ingestion requires a separately licensed API package and credentials. This
implementation remains zero-cost and does not pretend those credentials exist.
