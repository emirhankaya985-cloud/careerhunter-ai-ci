"""Bounded discovery of civilian, deadline-bearing public announcements.

Public notices stay outside ATS scoring, email discovery and application queues.
No page content is executed, no auth, forms, redirects, paid API or user profile upload.
"""
from __future__ import annotations

import hashlib
import re
import unicodedata
from datetime import date, datetime, timezone
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser
from zoneinfo import ZoneInfo

import httpx

from .config import load_yaml
from .models import Opportunity

PREFIX = "public-notice:"
AGENT = "CareerHunterAI"
MAX_BYTES = 1_000_000
MAX_DETAILS = 4
CIVIL = re.compile(
    r"universite|lisans|ogrenci|genc|genclik|burs|staj|gonullu|egitim|"
    r"yazilim|bilisim|elektronik|muhendis|teknoloji|yapay zeka|"
    r"software|engineering|student|undergraduate|youth|training|volunteer|"
    r"internship|scholarship|junior|ict|erasmus|interreg|surdurulebilir|iklim|"
    r"veri bilimi|siber guvenlik|unides|degisim program"
)
TARGET = re.compile(
    r"universite ogrenci|lisans ogrenci|son sinif|ogrenci topluluk|"
    r"genclik|genc(?:ler|lere|lik)|18.{0,8}30 yas|"
    r"undergraduate|university student|college student|young people|youth worker|"
    r"junior|entry.level|internship|staj|gonulluluk|volunteer|"
    r"yazilim gelistirici|software developer|muhendis|engineering"
)
INELIGIBLE = re.compile(
    r"yalnizca doktora|sadece doktora|doktora mezunu|yalnizca lise|"
    r"universite mezunu olmak|lisans mezunu olmak|completed bachelor.{0,30}required|"
    r"phd required|postdoctoral|basvuru ucreti zorunlu|application fee required"
)
OPEN = re.compile(r"basvur|application|apply|deadline|registration|kayit|call for|katilimci")
EXCLUDED = re.compile(
    r"savunma|silah|askeri|askerî|savas|saldiri|fuze|roket|fpv|drone|dron|"
    r"insansiz|iha\b|siha\b|sih[aı]|hava araci|hava savunma|muhimmat|"
    r"military|weapon|defen[cs]e|missile|interceptor|attack|combat|"
    r"armed force|unmanned|naval|nato\b|baykar|aselsan|roketsan|"
    r"ihale|tedarik|senior\b|director\b|principal\b|doktora sonrasi|"
    r"basvuru sonuclari|sonuclar aciklandi|application results|"
    r"basvuru suresi sona|basvurular sona|applications (?:are )?closed"
)
MONTHS = {name: i for i, names in enumerate((
    ("ocak", "january"), ("subat", "february"), ("mart", "march"),
    ("nisan", "april"), ("mayis", "may"), ("haziran", "june"),
    ("temmuz", "july"), ("agustos", "august"), ("eylul", "september"),
    ("ekim", "october"), ("kasim", "november"), ("aralik", "december"),
), 1) for name in names}
DATE_RE = re.compile(
    r"\b(\d{1,2})\s+(" + "|".join(MONTHS) + r")\s+(20\d{2})\b|"
    r"\b(\d{1,2})[./](\d{1,2})[./](20\d{2})\b|"
    r"\b(20\d{2})-(\d{2})-(\d{2})\b"
)
def normalized(value):
    value = value.casefold().replace("ı", "i")
    return "".join(c for c in unicodedata.normalize("NFKD", value) if not unicodedata.combining(c))


def clean(value):
    return " ".join(value.split())


def deadline_of(body, today):
    """Keep only explicit deadline dates; never infer from publication/event dates."""
    body = normalized(clean(body))
    found = set()
    matches = list(DATE_RE.finditer(body))
    for pos, match in enumerate(matches):
        a, b, c, d, e, f, g, h, i = match.groups()
        try:
            if a:
                parsed = date(int(c), MONTHS[b], int(a))
            elif d:
                parsed = date(int(f), int(e), int(d))
            else:
                parsed = date(int(g), int(h), int(i))
        except ValueError:
            continue
        prefix = body[max(0, match.start()-90):match.start()]
        suffix = body[match.end():match.end()+50]
        # Direct, first date after a deadline label, e.g. "Application deadline
        # (24h UTC): 10 January 2027". Never include a later unrelated date.
        direct = re.search(
            r"(?:son basvuru|basvuru son tarih|application deadline|deadline|"
            r"apply by|register by|application.{0,30}(?:close|until)|"
            r"son kayit tarihi)\b([^.!?;]{0,45})$", prefix
        )
        explicit = bool(direct and not DATE_RE.search(direct.group(1)))
        # Turkish end-of-range date: "Başvurular 17 Aralık 2026 -
        # 11 Şubat 2027 tarihleri arasında".
        if pos:
            previous = matches[pos-1]
            before = body[max(0, previous.start()-80):previous.start()]
            between = body[previous.end():match.start()]
            ranged = (re.search(r"basvur|application|registration", before)
                      and re.fullmatch(r"\s*(?:[-–—]|ile|to)\s*", between)
                      and re.match(r"\s*(?:tarihleri?\s*)?(?:arasinda|kadar|until)", suffix))
            explicit = explicit or bool(ranged)
        # "Başvurular 11 Şubat 2027'ye kadar" with no second date needed.
        until = re.match(r"[\s'’]*(?:ye|ya|e|a)?\s*kadar\b", suffix)
        if until and re.search(r"basvur|application|kayit", prefix):
            explicit = True
        if explicit:
            found.add(parsed)
    if len(found) != 1:
        return None
    result = found.pop()
    return result if today <= result else None


class Page(HTMLParser):
    def __init__(self, html):
        super().__init__(convert_charrefs=True)
        self.links = []
        self.visible = []
        self.article = []
        self.title = []
        self.suppressed = 0
        self.main = 0
        self.heading = 0
        self.href = None
        self.anchor = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style", "noscript", "nav", "footer", "aside", "header"}:
            self.suppressed += 1
        if self.suppressed:
            return
        if tag in {"main", "article"}:
            self.main += 1
        if tag == "h1":
            self.heading += 1
        if tag == "a":
            self.href = dict(attrs).get("href")
            self.anchor = []

    def handle_data(self, data):
        if self.suppressed:
            return
        self.visible.append(data)
        if self.main:
            self.article.append(data)
        if self.heading:
            self.title.append(data)
        if self.href:
            self.anchor.append(data)

    def handle_endtag(self, tag):
        if tag in {"script", "style", "noscript", "nav", "footer", "aside", "header"}:
            self.suppressed = max(0, self.suppressed-1)
        if self.suppressed:
            return
        if tag == "a" and self.href:
            self.links.append((self.href, clean(" ".join(self.anchor))))
            self.href = None
        if tag in {"main", "article"}:
            self.main = max(0, self.main-1)
        if tag == "h1":
            self.heading = max(0, self.heading-1)

    @property
    def text(self):
        # Join text nodes so labels separated by inline formatting remain readable.
        return " ".join(clean(x) for x in (self.article or self.visible) if clean(x))


def safe_detail(source, raw):
    origin = urlsplit(source["url"])
    try:
        p = urlsplit(urljoin(source["url"], raw))
        if p.scheme != "https" or p.netloc != origin.netloc or p.username or p.password:
            return None
        if not p.path.startswith(source.get("detail_prefix", "/")):
            return None
        if not p.path or p.path == "/" or p.path.rstrip("/") == origin.path.rstrip("/"):
            return None
        if p.path.endswith((".pdf", ".zip", ".docx", ".jpg", ".png")):
            return None
        # No arbitrary tracking/redirect/form query. SALTO details use paths.
        return urlunsplit((p.scheme, p.netloc, p.path, "", ""))
    except ValueError:
        return None


def fetch_text(client, url, robot=False):
    with client.stream("GET", url) as response:
        if robot and response.status_code in {404, 410}:
            return ""
        response.raise_for_status()
        content_type = response.headers.get("content-type", "").lower()
        if not robot and "text/html" not in content_type:
            raise ValueError("not_html")
        payload = bytearray()
        for chunk in response.iter_bytes():
            payload.extend(chunk)
            if len(payload) > MAX_BYTES:
                raise ValueError("page_too_large")
        return payload.decode(response.encoding or "utf-8", errors="replace")


def checked_page(html):
    """Distinguish access barriers and empty app shells from a valid zero-result page."""
    page = Page(html)
    visible = normalized(clean(" ".join(page.visible)))
    # Treat only short explicit interstitials as access barriers, not ordinary
    # pages mentioning CAPTCHA or JavaScript in their editorial text.
    if len(visible) < 500:
        if re.search(r"request rejected|access denied|please wait while your request is being verified|verify you are human|checking your browser", visible):
            raise ValueError("access_interstitial")
        if not page.links and (not visible or re.search(
                r"enable javascript|javascript enabled|javascript to continue", visible)):
            raise ValueError("empty_or_js_shell")
    return page


def failure_code(exc):
    """Allowlisted diagnostics only: never print exception text, URLs or response bodies."""
    if isinstance(exc, httpx.HTTPStatusError):
        return f"http_{exc.response.status_code}"
    if isinstance(exc, httpx.TimeoutException):
        return "timeout"
    if isinstance(exc, httpx.HTTPError):
        return "network_error"
    code = str(exc)
    if code in {"robots_denied", "robots_cadence_requires_adapter",
                "not_html", "page_too_large", "access_interstitial", "empty_or_js_shell",
                "esc_listing_unverified"}:
        return code
    return "invalid_response"


def mobility_candidate(source, url, title):
    """Allow only exact public ESC details or scholarship announcements."""
    mode = source.get("mobility")
    if mode == "esc":
        return bool(re.fullmatch(r"/solidarity/opportunity/[0-9]+_en", urlsplit(url).path))
    if mode == "study_au":
        return bool(re.search(r"\bscholarship|\bbursary|\bfellowship|\bfunding|\bgrant", normalized(title)))
    return False


def mobility_evidence(source, body):
    """Host location alone never establishes ESC sending-country eligibility."""
    words = normalized(body)
    if source.get("mobility") == "esc":
        countries = re.search(r"looking for participants from\s+(.{1,1800}?)\s+activity topics", words)
        if not countries or not re.search(r"\b(?:turkiye|turkey)\b", countries.group(1)):
            return None
        if not re.search(r"accommodation,? food and transport arrangements", words):
            return None
        return "Türkiye katılımcı ülkeleri arasında; gün, yol, konaklama, cep harçlığı ve vize ayrıca teyit edilmeli."
    if source.get("mobility") == "study_au":
        if not re.search(r"scholarship|bursary|fellowship|funding|grant", words):
            return None
        if not re.search(r"international students|international applicants|turkiye|turkey", words):
            return None
        return "Avustralya eğitim desteği; ülke uygunluğu, burs tutarı, eğitim/vize giderleri ve çalışma hakkı teyit edilmeli. İş garantisi değildir."
    return None


def collect_source(source, client, now, detail_failures=None):
    base = urlsplit(source["url"])
    robots_url = urlunsplit((base.scheme, base.netloc, "/robots.txt", "", ""))
    robots = RobotFileParser()
    robots.parse(fetch_text(client, robots_url, robot=True).splitlines())
    if not robots.can_fetch(AGENT, source["url"]):
        raise ValueError("robots_denied")
    # Do not violate a site's requested slower request cadence.
    if (robots.crawl_delay(AGENT) or robots.crawl_delay("*") or
            robots.request_rate(AGENT) or robots.request_rate("*")):
        raise ValueError("robots_cadence_requires_adapter")
    listing = checked_page(fetch_text(client, source["url"]))
    if source.get("mobility") == "esc" and not any(
            mobility_candidate(source, url, title) for href, title in listing.links
            if (url := safe_detail(source, href))):
        raise ValueError("esc_listing_unverified")
    seen = set()
    attempts = 0
    result = []
    for href, title in listing.links:
        if attempts >= MAX_DETAILS:
            break
        key = normalized(title)
        url = safe_detail(source, href)
        if not url or url in seen or not robots.can_fetch(AGENT, url):
            continue
        mode = source.get("mobility")
        if mode:
            if not mobility_candidate(source, url, title) or EXCLUDED.search(key):
                continue
        elif not (8 <= len(title) <= 240 and CIVIL.search(key) and not EXCLUDED.search(key)):
            continue
        seen.add(url)
        attempts += 1
        try:
            detail = checked_page(fetch_text(client, url))
            body = detail.text
            name = clean(" ".join(detail.title)) or title
            words = normalized(name + "\n" + body)
            today = now.astimezone(ZoneInfo("Europe/Istanbul")).date()
            deadline = deadline_of(body, today)
            mobility_note = mobility_evidence(source, body) if mode else None
            if (not deadline or not OPEN.search(words) or INELIGIBLE.search(words)
                    or EXCLUDED.search(words) or len(name) > 240
                    or (mode and not mobility_note)
                    or (not mode and (not CIVIL.search(words) or not TARGET.search(words)))):
                continue
            code = hashlib.sha256(url.rstrip("/").encode()).hexdigest()
            kind = source["kind"]
            evidence = ("Resmi duyuru; başvuru/öğrenci koşulları ayrıca teyit edilmeli."
                        if kind == "official" else
                        "İkincil kaynak; resmi ilan ve uygunluk henüz doğrulanmadı.")
            if mobility_note:
                evidence += " " + mobility_note
            if re.search(r"ogrenci topluluk|student club|proje koordinator", words):
                evidence += " Topluluk/kurum üzerinden başvuru şartı olabilir."
            result.append(Opportunity(
                opportunity_id=PREFIX+code, title=name, company=source["name"],
                job_url=url, status="discovered", updated_at=now,
                notes=f"{evidence} Son başvuru: {deadline.isoformat()} | Liste: {source['url']}",
            ))
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in {401, 403, 429}:
                # Stop requesting this source at the first access barrier. Preserve
                # already verified records when the caller tracks partial failures.
                if detail_failures is None:
                    raise
                detail_failures.append(failure_code(exc))
                break
            if exc.response.status_code not in {404, 410} and detail_failures is not None:
                detail_failures.append(failure_code(exc))
        except (httpx.HTTPError, ValueError) as exc:
            reason = failure_code(exc)
            if detail_failures is not None:
                detail_failures.append(reason)
            if reason == "access_interstitial":
                # An explicit verification/access page is also a source barrier.
                # Never keep probing further details after such a response.
                if detail_failures is None:
                    raise
                break
        if attempts >= MAX_DETAILS:
            break
    return result


def scan_public_notices(repo, now=None):
    """Rotate four source checks per collector invocation; no new scheduler."""
    now = now or datetime.now(timezone.utc)
    config = load_yaml("public_notices.yaml")
    today = now.astimezone(ZoneInfo("Europe/Istanbul")).date().isoformat()
    sources = [source for source in config.get("sources", [])
               if today >= str(source.get("available_after", "0001-01-01"))]
    metrics = {"checked": 0, "failures": 0, "found": 0, "new": 0}
    # Stage 1 deploys the reader before any production notice can be stored.
    if config.get("enabled") is not True or not sources:
        return metrics
    # Existing UTC-hour collector/backup owns cadence and concurrency.
    start = now.hour * 4 % len(sources)
    batch = (sources + sources)[start:start+min(4, len(sources))]
    with httpx.Client(timeout=4, follow_redirects=False, trust_env=False,
                      headers={"User-Agent": AGENT, "Accept": "text/html,text/plain"}) as client:
        for source in batch:
            metrics["checked"] += 1
            source_id = re.sub(r"[^a-z0-9_-]", "_", str(source.get("id", "unknown")).lower())[:50]
            detail_failures = []
            try:
                items = collect_source(source, client, now, detail_failures=detail_failures)
            except (httpx.HTTPError, ValueError) as exc:
                metrics["failures"] += 1
                print(f"Public notice source: {source_id} status=failed reason={failure_code(exc)}")
                continue
            if detail_failures:
                metrics["failures"] += 1
                print(f"Public notice source: {source_id} status=partial reasons={','.join(sorted(set(detail_failures)))} found={len(items)}")
            else:
                print(f"Public notice source: {source_id} status=ok found={len(items)}")
            metrics["found"] += len(items)
            for item in items:
                metrics["new"] += repo.upsert_public_notice(item)
    return metrics
