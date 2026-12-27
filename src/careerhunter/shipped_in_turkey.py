"""Shipped in Turkey: static employer discovery, verified ATS jobs only.

No JS execution, undocumented API, user data, forms, redirects, or paid services.
Only the public hiring index and same-origin company pages can be requested.
A profile without a direct supported ATS job link is not an imported job.
"""
from __future__ import annotations

import re
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import httpx

from .agents.job_hunter import SOURCE_CLASSES
from .models import utc_now
from .public_notices import AGENT, EXCLUDED, checked_page, fetch_text, normalized
from .unemployment_center import SKIP, TR, board_key

INDEX = "https://www.shippedinturkey.com/en/lists/hiring/"
ROBOTS = "https://www.shippedinturkey.com/robots.txt"
MAX_PROFILES = 4
MAX_BOARDS = 4


class HiringIndex(HTMLParser):
    """Extract only the company anchor and bold company name from the hiring table."""

    def __init__(self, html):
        super().__init__(convert_charrefs=True)
        self.companies = {}
        self.url = None
        self.bold = False
        self.name = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "a":
            self.url = None
            self.name = []
            self.bold = False
            if "tco" not in (values.get("class") or "").split():
                return
            try:
                url = urljoin(INDEX, values.get("href") or "")
                parts = urlsplit(url)
            except ValueError:
                return
            if (parts.scheme == "https" and parts.netloc == urlsplit(INDEX).netloc
                    and re.fullmatch(r"/en/startups/[a-z0-9-]{1,100}/", parts.path)
                    and not parts.query and not parts.fragment):
                self.url = url
        elif tag == "b" and self.url:
            self.bold = True

    def handle_data(self, data):
        if self.bold:
            self.name.append(data)

    def handle_endtag(self, tag):
        if tag == "b":
            self.bold = False
        elif tag == "a" and self.url:
            name = " ".join(" ".join(self.name).split())
            if 1 <= len(name) <= 120 and not EXCLUDED.search(normalized(name)):
                self.companies[self.url] = name
            self.url = None
            self.bold = False


def collect_candidates(client, hour, counts):
    robots = RobotFileParser()
    robots.parse(fetch_text(client, ROBOTS, robot=True).splitlines())
    if not robots.can_fetch(AGENT, INDEX):
        raise ValueError("robots_denied")
    if (robots.crawl_delay(AGENT) or robots.crawl_delay("*")
            or robots.request_rate(AGENT) or robots.request_rate("*")):
        raise ValueError("robots_cadence_requires_adapter")
    html = fetch_text(client, INDEX)
    checked_page(html)
    companies = list(HiringIndex(html).companies.items())
    if not companies:
        raise ValueError("no_hiring_index")
    counts["companies"] = len(companies)
    # Rotate across all listed employers without following arbitrary links.
    start = hour * MAX_PROFILES % len(companies)
    choices = (companies + companies)[start:start + min(MAX_PROFILES, len(companies))]
    wanted = {}
    for url, company in choices:
        if not robots.can_fetch(AGENT, url):
            continue
        counts["profiles"] += 1
        try:
            page = checked_page(fetch_text(client, url))
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in {401, 403, 429}:
                raise  # Stop immediately on access blocks; do not retry or bypass.
            counts["failures"] += 1
            continue
        except (httpx.HTTPError, ValueError):
            counts["failures"] += 1
            continue
        for link, _ in page.links:
            key = board_key(link)
            if key:
                wanted.setdefault(key, company)
    return wanted


def discover(companies, existing, hour):
    known = {(vendor, c[vendor].lower()) for c in companies
             for vendor in SOURCE_CLASSES if c.get(vendor)}
    seen = {(job.source, job.job_id) for job in existing}
    counts = dict(companies=0, profiles=0, links=0, boards=0, verified=0, failures=0)
    try:
        with httpx.Client(timeout=4, follow_redirects=False, trust_env=False,
                          headers={"User-Agent": AGENT, "Accept": "text/html,text/plain"}) as client:
            candidates = collect_candidates(client, hour, counts)
    except (httpx.HTTPError, ValueError):
        counts["failures"] += 1
        return [], counts
    counts["links"] = len(candidates)
    boards = {}
    for (vendor, slug, ident), company in candidates.items():
        if (vendor, slug.lower()) not in known and (vendor, ident) not in seen:
            # Reject conflicting company labels for a board.
            boards.setdefault((vendor, slug), {})[ident] = company
    result = []
    for (vendor, slug), wanted in list(boards.items())[:MAX_BOARDS]:
        names = set(wanted.values())
        if len(names) != 1:
            continue
        counts["boards"] += 1
        try:
            source = SOURCE_CLASSES[vendor](timeout=8, retries=1)
            for job in source.fetch(next(iter(names)), slug):
                if job.job_id not in wanted or (vendor, job.job_id) in seen:
                    continue
                if board_key(str(job.job_url)) != (vendor, slug, job.job_id):
                    continue
                if SKIP.search(job.title) or EXCLUDED.search(normalized(job.title)):
                    continue
                if job.application_deadline and job.application_deadline < utc_now():
                    continue
                if not TR.search(job.location) and not (
                    job.remote_type == "remote"
                    and re.search(r"\b(worldwide|anywhere)\b", job.location, re.I)
                ):
                    continue
                seen.add((vendor, job.job_id))
                result.append(job)
        except Exception:
            counts["failures"] += 1
    counts["verified"] = len(result)
    return result, counts
