"""Private CareerHunter dashboard for reading scanned jobs and application emails.

Start: uvicorn careerhunter.private_site:app --host 127.0.0.1 --port 8765
Deployment needs DASHBOARD_DATABASE_URL (prefer a SELECT-only PostgreSQL user),
DASHBOARD_PASSWORD and DASHBOARD_SESSION_SECRET. No default credentials exist.
"""
from __future__ import annotations

import hmac
import hashlib
import logging
import os
import time
from contextlib import asynccontextmanager
from functools import lru_cache
from threading import BoundedSemaphore
from urllib.parse import parse_qs

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse
from itsdangerous import BadSignature, URLSafeTimedSerializer
from sqlalchemy import Integer, cast, create_engine, func, or_, select, tuple_
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.engine import Engine
from sqlalchemy.engine.url import make_url
from sqlalchemy.exc import ArgumentError

from .config import load_yaml
from .database import DatabaseRepository, contacts, jobs, runs
from .models import Job, utc_now
from .private_site_view import render_dashboard, render_login
from .scheduled_scan import router as scan_router
from .cloud_backup import router as cloud_backup_router
from .neon_reconcile import router as neon_reconcile_router
from .neon_incremental_api import router as neon_incremental_router
from .pg_restore_acceptance import router as pg_restore_acceptance_router
from .oauth_information import router as oauth_information_router

logger = logging.getLogger(__name__)
SESSION_AGE = 12 * 60 * 60
MAX_LOGIN_ATTEMPTS = 10
LOGIN_WINDOW = 15 * 60
APPLICATION_STATUSES = {"reviewed", "applied", "interview", "offer", "rejected", "closed"}
# Avoid stacking full assistant histories during refreshes on a small instance.
_assistant_slot = BoundedSemaphore(1)
failed_logins: dict[str, list[float]] = {}


def _settings() -> tuple[str, str, str, bool]:
    password = os.environ.get("DASHBOARD_PASSWORD", "")
    secret = os.environ.get("DASHBOARD_SESSION_SECRET", "")
    # Preserve the original Render URL unchanged for a one-setting rollback.
    # A Neon opt-in changes only the effective connection used by all app
    # readers, OIDC scanners and digest routes (via this shared _settings).
    database = os.environ.get("DASHBOARD_DATABASE_URL", "")
    explicit_target = os.environ.get("CAREERHUNTER_DB_TARGET")
    target = (explicit_target if explicit_target is not None else "render").strip().lower()
    # Do not silently fall back to the expiring legacy Render database if the
    # target selector disappears from a Neon-configured production deployment.
    # A deliberate, explicitly selected "render" rollback still works.
    if (os.environ.get("RENDER") and explicit_target is None
            and os.environ.get("CAREERHUNTER_NEON_DATABASE_URL", "").strip()):
        raise RuntimeError("Production database target must be explicit with Neon configured")
    if target == "neon":
        neon = os.environ.get("CAREERHUNTER_NEON_DATABASE_URL", "")
        try:
            parsed_neon = make_url(neon)
            valid_neon = (parsed_neon.get_backend_name() == "postgresql"
                          and (parsed_neon.host or "").lower().endswith(".neon.tech")
                          and parsed_neon.database == "careerhunter_live"
                          and bool(parsed_neon.username))
        except (ArgumentError, ValueError, TypeError):
            valid_neon = False
        if not valid_neon:
            raise RuntimeError("Neon cutover requires a verified dedicated target")
        database = neon
    elif target != "render":
        raise RuntimeError("Unknown CareerHunter database target")
    secure = os.environ.get("DASHBOARD_SECURE_COOKIE", "true").lower() != "false"
    if len(password) < 16 or len(secret) < 32 or len(database) < 8:
        raise RuntimeError("DASHBOARD_PASSWORD (16+), DASHBOARD_SESSION_SECRET (32+) "
                           "and DASHBOARD_DATABASE_URL are required")
    if os.environ.get("RENDER") and not secure:
        raise RuntimeError("Secure cookies cannot be disabled in Render")
    if database.startswith("sqlite:///"):
        if os.environ.get("DASHBOARD_ALLOW_SQLITE_TEST") != "true":
            raise RuntimeError("SQLite requires explicit test-only opt-in")
        return password, secret, database, secure
    # SQLAlchemy's default PostgreSQL driver is psycopg2, not installed here.
    # Force the installed psycopg3 driver on both hosted URL variants.
    if database.startswith("postgres://"):
        database = "postgresql+psycopg://" + database[len("postgres://"):]
    elif database.startswith("postgresql://"):
        database = "postgresql+psycopg://" + database[len("postgresql://"):]
    if not database.startswith("postgresql+psycopg://"):
        raise RuntimeError("Dashboard must use a PostgreSQL read-only connection")
    url = make_url(database)
    if not url.host or not url.database or not url.username:
        raise RuntimeError("Dashboard PostgreSQL URL is missing connection fields")
    return password, secret, database, secure


def _crm_write_database_url() -> str:
    """Use a separate, tightly scoped writer for owner-confirmed CRM changes."""
    value = os.environ.get("CAREERHUNTER_CRM_DATABASE_URL", "").strip()
    if not value:
        raise RuntimeError("Owner CRM write connection is not configured")
    try:
        write_url = make_url(value)
        read_url = make_url(_settings()[2])
    except (ArgumentError, ValueError, TypeError) as exc:
        raise RuntimeError("Invalid CRM write connection") from exc
    # Never allow the dashboard to write to a different database or provider.
    # The narrow role differs from the dashboard's SELECT-only role by design.
    if (write_url.get_backend_name() != "postgresql"
            or not (write_url.host or "").lower().endswith(".neon.tech")
            or write_url.database != "careerhunter_live"
            or write_url.database != read_url.database
            or write_url.username == read_url.username):
        raise RuntimeError("CRM writer must be a separate role on careerhunter_live")
    if value.startswith("postgres://"):
        value = "postgresql+psycopg://" + value[len("postgres://"):]
    elif value.startswith("postgresql://"):
        value = "postgresql+psycopg://" + value[len("postgresql://"):]
    if not value.startswith("postgresql+psycopg://"):
        raise RuntimeError("CRM writer must use PostgreSQL")
    return value


@lru_cache(maxsize=1)
def _get_crm_write_engine() -> Engine:
    return create_engine(_crm_write_database_url(), pool_pre_ping=True, pool_size=1,
                         max_overflow=0)


def _cookie_name(secure: bool) -> str:
    return "__Host-careerhunter" if secure else "careerhunter_local"


def _signer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(_settings()[1], salt="careerhunter-private-owner-session-v1")


def _credential_fingerprint(password: str, secret: str) -> str:
    """Invalidate old sessions when the site password is rotated."""
    return hmac.new(secret.encode(), password.encode(), hashlib.sha256).hexdigest()


def _authenticated(request: Request) -> bool:
    cookie = request.cookies.get(_cookie_name(_settings()[3]))
    if not cookie:
        return False
    try:
        value = _signer().loads(cookie, max_age=SESSION_AGE)
        if not isinstance(value, dict) or value.get("scope") != "owner":
            return False
        password, secret, _, _ = _settings()
        return hmac.compare_digest(
            str(value.get("credential_version", "")),
            _credential_fingerprint(password, secret),
        )
    except BadSignature:
        return False


def _bootstrap_fresh_schema_if_requested(database_url: str) -> None:
    """Explicit one-time setup for an entirely empty Render PostgreSQL database.

    Never migrate or write to an existing database. Disable the flag after setup.
    The normal dashboard engine remains read-only.
    """
    if os.environ.get("DASHBOARD_BOOTSTRAP_SCHEMA") != "true":
        return
    if not database_url.startswith("postgresql+psycopg://"):
        raise RuntimeError("Schema bootstrap requires PostgreSQL")
    from sqlalchemy import inspect, insert
    from .database import metadata, schema_versions, SCHEMA_VERSION
    from .models import utc_now

    bootstrap_engine = create_engine(database_url, pool_pre_ping=True)
    try:
        with bootstrap_engine.begin() as connection:
            if inspect(connection).get_table_names():
                logger.info("Schema bootstrap skipped: database is not empty")
                return
            metadata.create_all(connection)
            connection.execute(insert(schema_versions).values(
                version=SCHEMA_VERSION, applied_at=utc_now().isoformat()
            ))
            logger.info("Fresh CareerHunter PostgreSQL schema initialized")
    finally:
        bootstrap_engine.dispose()


@lru_cache(maxsize=1)
def _get_engine() -> Engine:
    url = _settings()[2]
    # Intentionally do NOT call DatabaseRepository.__init__/initialize:
    # those methods create tables and write schema migration records.
    connect_args = ({"options": "-c default_transaction_read_only=on"}
                    if url.startswith("postgresql+psycopg://") else {})
    return create_engine(url, pool_pre_ping=True, pool_size=3, max_overflow=0,
                         connect_args=connect_args)


def _repo() -> DatabaseRepository:
    # Reuse existing bounded SELECT queries without running schema creation.
    repo = object.__new__(DatabaseRepository)
    repo.engine = _get_engine()
    return repo


def _job_rows(page: int, query: str, limit: int = 40,
              order: str = "fit") -> tuple[list[Job], bool]:
    stmt = select(jobs.c.payload)
    if order == "fit":
        # JSON is stored in TEXT for SQLite/PostgreSQL portability.
        # Extract scores inside SQL: paging must happen after sorting.
        if _get_engine().dialect.name == "postgresql":
            score = cast(func.jsonb_extract_path_text(
                cast(jobs.c.payload, JSONB), "match_score"), Integer)
        else:
            score = cast(func.json_extract(jobs.c.payload, "$.match_score"), Integer)
        stmt = stmt.order_by(score.desc().nullslast(), jobs.c.last_verified_at.desc())
    else:
        stmt = stmt.order_by(jobs.c.last_verified_at.desc())
    if query:
        escaped = (
            query.casefold().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        )
        pattern = f"%{escaped}%"
        stmt = stmt.where(or_(
            func.lower(jobs.c.company).like(pattern, escape="\\"),
            func.lower(jobs.c.title).like(pattern, escape="\\"),
            func.lower(jobs.c.location).like(pattern, escape="\\"),
        ))
    stmt = stmt.limit(limit + 1).offset((page - 1) * limit)
    with _get_engine().connect() as connection:
        values = connection.execute(stmt).scalars().all()
    return [Job.model_validate_json(value) for value in values[:limit]], len(values) > limit


def _assistant_jobs(engine: Engine, limit: int) -> tuple[list[Job], list[Job]]:
    """Fetch overlapping history and open listings once, preserving both limits."""
    order = (jobs.c.last_verified_at.desc(), jobs.c.source, jobs.c.job_id)
    keys = select(jobs.c.source, jobs.c.job_id).order_by(*order).limit(limit)
    history_keys = keys.subquery()
    active_keys = keys.where(jobs.c.closed_at.is_(None)).subquery()
    wanted = select(history_keys).union(select(active_keys))
    query = (
        select(jobs.c.payload, jobs.c.closed_at)
        .where(tuple_(jobs.c.source, jobs.c.job_id).in_(wanted))
        .order_by(*order)
    )
    history, active = [], []
    with engine.connect() as connection:
        # Server-side batches keep the driver from buffering every JSON document.
        for payload, closed_at in connection.execute(query.execution_options(yield_per=64)):
            job = Job.model_validate_json(payload)
            if len(history) < limit:
                history.append(job)
            if closed_at is None and len(active) < limit:
                active.append(job)
    return history, active


def _panel_data(view: str, query: str, page: int, order: str = "fit") -> dict:
    repo = _repo()
    from datetime import timedelta
    from .models import utc_now

    since = utc_now() - timedelta(hours=24)
    summary = repo.aggregate_job_counts(since)
    groups = repo.aggregate_country_counts(since)
    # For larger installations, contacts can be paginated as well; current
    # project size is small enough to give the owner the full list.
    people = repo.list_contacts(limit=2000)
    countries = [
        {"code": code, "flag": flag, "name": name,
         "total": groups.get(name, {}).get("total", 0),
         "new": groups.get(name, {}).get("new_24h", 0)}
        for code, flag, name in (
            ("US", "🇺🇸", "United States"), ("GB", "🇬🇧", "United Kingdom"),
            ("AU", "🇦🇺", "Australia"), ("TR", "🇹🇷", "Türkiye"),
        )
    ]
    rows, next_page = _job_rows(page if view == "jobs" else 1,
                                query if view == "jobs" else "",
                                limit=40 if view == "jobs" else 8,
                                order=order if view == "jobs" else "recent") if view in {"jobs", "overview"} else ([], False)
    inbox = {}
    if view == "inbox":
        from .gmail_inbox import review_inbox
        # Matching is only a suggestion. Gmail remains read-only and this view
        # never updates an application record.
        inbox = review_inbox(repo.list_opportunities(limit=10000))
    assistant = []
    application_counts = {}
    backlog = []
    backlog_total = 0
    tracked = []
    application_analytics = {}
    if view == "assistant":
        from .application_assistant import HISTORY_LIMIT, application_stats, build_plan
        from .application_queue import queue_rows
        from .personal_profile import load_match_profile

        profile = {}
        if os.environ.get("CAREERHUNTER_PROFILE_JSON", "").strip():
            try:
                profile = load_match_profile(getattr(repo, "engine", None))
            except (ValueError, RuntimeError):
                logger.warning("Private matching profile unavailable for CV draft")
        history, active = _assistant_jobs(repo.engine, HISTORY_LIMIT)
        queue_items = repo.list_opportunities(limit=10000)
        opportunities = queue_items[:HISTORY_LIMIT]
        assistant = build_plan(active, history, opportunities, people, profile, utc_now())
        application_counts = application_stats(opportunities)
        application_analytics = application_stats(opportunities, include_rates=True)
        pending = queue_rows(repo, history, active, utc_now(), items=queue_items)
        backlog_total = len(pending)
        backlog = pending[(page - 1) * 40:page * 40]
        tracked = [item for item in opportunities
                   if item.status in {"applied", "interview", "offer", "rejected"}]
    return {
        "public_notices": repo.list_public_notices(limit=50) if view == "overview" else [],
        "manual_notice_sources": (load_yaml("public_notices.yaml").get("manual_sources", [])
                                  if view == "overview" else []),
        "assistant": assistant, "application_counts": application_counts,
        "application_analytics": application_analytics, "inbox": inbox,
        "backlog": backlog, "backlog_total": backlog_total, "tracked": tracked,
        "view": view,
        "heading": {"overview": "Kariyer kontrol merkezi", "jobs": "İş fırsatları",
                    "people": "Doğrulanmış başvuru e-postaları", "assistant": "Başvuru asistanı", "inbox": "Gelen başvuru yanıtları"}[view],
        "subtitle": {"overview": "İş fırsatlarını ve tarama durumunu tek yerden izle.",
                     "jobs": "Profiline göre sıralanan, kaynağı doğrulanmış iş ilanları.",
                     "people": "Resmi ilanda başvuru için açıkça belirtilen kurumsal e-posta adresleri.",
                     "assistant": "Kalıcı manuel başvuru kuyruğu ve en uygun ilanlar.",
                     "inbox": "Salt okunur Gmail sınıflandırması."}[view],
        "metrics": {"total": summary["total"], "new": summary["new_24h"],
                    "people": len([p for p in people if p.category == "job_application_email"]),
                    "drafts": 0},
        "countries": countries, "people": people if view == "people" else [],
        "latest": repo.latest_run() if view == "overview" else None,
        "job_rows": rows, "has_next": next_page, "page": page, "query": query,
        "sort": order,
    }


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = _settings()  # Fail closed if secrets are absent.
    _bootstrap_fresh_schema_if_requested(settings[2])
    yield
    if _get_engine.cache_info().currsize:
        _get_engine().dispose()
        _get_engine.cache_clear()
    if _get_crm_write_engine.cache_info().currsize:
        _get_crm_write_engine().dispose()
        _get_crm_write_engine.cache_clear()


app = FastAPI(title="CareerHunter Private Dashboard", docs_url=None,
              redoc_url=None, openapi_url=None, lifespan=lifespan)


app.include_router(scan_router)
app.include_router(cloud_backup_router)
app.include_router(neon_reconcile_router)
app.include_router(neon_incremental_router)
app.include_router(pg_restore_acceptance_router)
app.include_router(oauth_information_router)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store, private"
    response.headers["Pragma"] = "no-cache"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Content-Security-Policy"] = (
        "default-src 'none'; style-src 'unsafe-inline'; "
        "form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
    )
    if _settings()[3]:
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    return response


@app.get("/healthz")
def health() -> PlainTextResponse:
    return PlainTextResponse("ok")


@app.get("/versionz")
def version() -> PlainTextResponse:
    """Deployment identity only: public commit SHA, never secrets or user data."""
    sha = os.environ.get("RENDER_GIT_COMMIT", "").strip().lower()
    if len(sha) != 40 or any(character not in "0123456789abcdef" for character in sha):
        # A release must not be accepted if the deployed identity is unknown.
        return PlainTextResponse("unknown", status_code=503)
    return PlainTextResponse(sha)


@app.get("/readyz")
def ready() -> PlainTextResponse:
    """Readiness proves the configured database and minimum schema are readable."""
    try:
        with _get_engine().connect() as connection:
            # Check SELECT access even on empty tables, without counting all rows.
            connection.execute(select(*(
                select(1).select_from(table).exists() for table in (jobs, contacts, runs)
            ))).one()
    except Exception as exc:
        logger.warning("Dashboard readiness failed (%s)", type(exc).__name__)
        return PlainTextResponse("unavailable", status_code=503)
    return PlainTextResponse("ready")


@app.get("/robots.txt")
def robots() -> PlainTextResponse:
    return PlainTextResponse("User-agent: *\nDisallow: /\n")


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    if _authenticated(request):
        return RedirectResponse("/", status_code=303)
    return HTMLResponse(render_login())


@app.post("/login")
async def login(request: Request):
    ip = request.client.host if request.client else "unknown"
    now = time.monotonic()
    failures = [t for t in failed_logins.get(ip, []) if now - t < LOGIN_WINDOW]
    if len(failures) >= MAX_LOGIN_ATTEMPTS:
        return HTMLResponse(render_login("Çok fazla deneme. Daha sonra tekrar dene."), status_code=429)
    if request.headers.get("content-type", "").split(";")[0] != "application/x-www-form-urlencoded":
        return PlainTextResponse("Unsupported login form", status_code=415)
    # Chunked requests can omit Content-Length; enforce the limit while reading.
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > 2048:
            return PlainTextResponse("Request too large", status_code=413)
    password = parse_qs(body.decode("utf-8", errors="replace")).get("password", [""])[0]
    expected, _, _, secure = _settings()
    if not hmac.compare_digest(password.encode(), expected.encode()):
        failures.append(now)
        failed_logins[ip] = failures
        return HTMLResponse(render_login("Şifre hatalı, tekrar dene."), status_code=401)
    failed_logins.pop(ip, None)
    response = RedirectResponse("/", status_code=303)
    value = _signer().dumps({
        "scope": "owner",
        "credential_version": _credential_fingerprint(expected, _settings()[1]),
    })
    response.set_cookie(_cookie_name(secure), value, max_age=SESSION_AGE, path="/",
                        secure=secure, httponly=True, samesite="strict")
    return response


@app.post("/logout")
def logout(request: Request):
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(_cookie_name(_settings()[3]), path="/")
    return response


@app.post("/applications/{opportunity_id}/status")
async def update_application_status(request: Request, opportunity_id: str):
    """Record an owner-confirmed application outcome; never submits externally."""
    if not _authenticated(request):
        return RedirectResponse("/login", status_code=303)
    if (len(opportunity_id) > 300 or ":" not in opportunity_id
            or any(ord(ch) < 32 for ch in opportunity_id)):
        return PlainTextResponse("Invalid opportunity", status_code=400)
    if request.headers.get("content-type", "").split(";")[0] != "application/x-www-form-urlencoded":
        return PlainTextResponse("Unsupported form", status_code=415)
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > 4096:
            return PlainTextResponse("Request too large", status_code=413)
    form = parse_qs(body.decode("utf-8", errors="replace"))
    status = form.get("status", [""])[0]
    token = form.get("csrf", [""])[0]
    confirmation = form.get("confirmed", [""])[0]
    if status not in APPLICATION_STATUSES or confirmation != "yes":
        return PlainTextResponse("Confirm the status and choose a valid value", status_code=400)
    try:
        csrf = URLSafeTimedSerializer(_settings()[1], salt="careerhunter-application-status-csrf-v1")
        payload = csrf.loads(token, max_age=SESSION_AGE)
        if payload != {"scope": "application-status", "id": opportunity_id}:
            raise BadSignature("invalid scope")
    except BadSignature:
        return PlainTextResponse("Form expired; reload the page", status_code=403)
    if request.headers.get("origin") and request.headers["origin"].rstrip("/") != str(request.base_url).rstrip("/"):
        return PlainTextResponse("Origin check failed", status_code=403)
    try:
        repo = object.__new__(DatabaseRepository)
        repo.engine = _get_crm_write_engine()
        item = repo.get_opportunity(opportunity_id)
        if item is None:
            return PlainTextResponse("Opportunity not found", status_code=404)
        item.status = status
        item.updated_at = utc_now()
        if status == "applied" and item.applied_at is None:
            item.applied_at = item.updated_at
        repo.upsert_opportunity(item)
    except (RuntimeError, ValueError):
        logger.warning("Application status update unavailable")
        return PlainTextResponse("Status update is not configured", status_code=503)
    except Exception as exc:
        logger.error("Application status update failed (%s)", type(exc).__name__)
        return PlainTextResponse("Status update failed", status_code=503)
    return RedirectResponse("/?view=assistant&updated=1", status_code=303)


@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    if not _authenticated(request):
        return RedirectResponse("/login", status_code=303)
    view = request.query_params.get("view", "overview")
    if view not in {"overview", "jobs", "people", "assistant", "inbox"}:
        view = "overview"
    q = request.query_params.get("q", "")[:80].strip()
    try:
        page = min(max(int(request.query_params.get("page", "1")), 1), 1000)
    except ValueError:
        page = 1
    order = request.query_params.get("sort", "fit")
    if order not in {"fit", "recent"}:
        order = "fit"
    if view == "assistant" and not _assistant_slot.acquire(blocking=False):
        return PlainTextResponse("Asistan hazırlanıyor. Birkaç saniye sonra tekrar deneyin.",
                                 status_code=429, headers={"Retry-After": "5"})
    try:
        panel = _panel_data(view, q, page, order)
        if view == "assistant":
            csrf = URLSafeTimedSerializer(_settings()[1], salt="careerhunter-application-status-csrf-v1")
            panel["csrf_tokens"] = {
                item.opportunity_id: csrf.dumps({"scope": "application-status", "id": item.opportunity_id})
                for item in [row["item"] for row in panel["backlog"]] + panel["tracked"]
            }
            panel["request_updated"] = request.query_params.get("updated") == "1"
        return HTMLResponse(render_dashboard(**panel))
    except Exception as exc:
        # Never disclose DB URLs, SQL or person records to the browser.
        logger.error("Owner dashboard query failed (%s)", type(exc).__name__)
        return HTMLResponse(
            "<h1>Veri kaynağına bağlanılamadı.</h1><p>Biraz sonra tekrar dene.</p>",
            status_code=503,
        )
    finally:
        if view == "assistant":
            _assistant_slot.release()
