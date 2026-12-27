"""Guarded automatic job application mailer via HTTPS Gmail Webhook:
- Only emails verified corporate addresses explicitly listed with 'apply by email' wording
- Minimum match score: 80+
- Hard daily cap: 3 applications/day (UTC), persisted in existing `runs` table
- Strict lifetime deduplication per job and per recipient email
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime, timezone
from typing import Any

from .webhook_digest import post_with_retry

EMAIL_RE = re.compile(r"(?<![\w.+-])[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}(?![\w-])", re.I)
PERSONAL_DOMAINS = frozenset({"gmail.com", "yahoo.com", "outlook.com", "hotmail.com", "icloud.com", "proton.me", "protonmail.com"})
BLOCKED_LOCAL_RE = re.compile(r"(?:no[-_.]?reply|do[-_.]?not[-_.]?reply|privacy|legal|support|abuse|postmaster|security)", re.I)
APPLY_CONTEXT_RE = re.compile(
    r"\b(?:email|e-mail)\s+(?:your\s+)?application\b"
    r"|\b(?:send|submit|forward)\s+(?:your\s+)?(?:application|cv|resume)\b"
    r"|\bapplications?\s+(?:are\s+)?(?:accepted\s+)?(?:by|via)\s+(?:email|e-mail)\b"
    r"|\bapply\s+(?:by|via)\s+(?:email|e-mail)\b",
    re.I,
)


def extract_verified_apply_email(description: str) -> str | None:
    if not description:
        return None
    for m in EMAIL_RE.finditer(description):
        addr = m.group(0).strip().lower()
        local, _, domain = addr.rpartition("@")
        if domain in PERSONAL_DOMAINS or BLOCKED_LOCAL_RE.search(local):
            continue
        start, end = m.span()
        ctx = description[max(0, start - 200) : min(len(description), end + 200)]
        if APPLY_CONTEXT_RE.search(ctx):
            return addr
    return None


def dedup_key(addr: str, job_url: str) -> str:
    return hashlib.sha256(f"{addr.lower()}|{job_url.lower()}".encode("utf-8")).hexdigest()[:32]


def select_apply_candidates(
    raw_payloads: list[Any],
    already_sent_keys: set[str],
    already_emailed_addrs: set[str],
    remaining_quota: int,
    min_score: float = 80.0,
) -> list[dict[str, Any]]:
    if remaining_quota <= 0:
        return []
    out: list[dict[str, Any]] = []
    seen_addrs: set[str] = set(already_emailed_addrs)
    for p in raw_payloads:
        item = p if isinstance(p, dict) else json.loads(p)
        sc_raw = item.get("fit_score") or item.get("match_score") or item.get("score") or 0
        try:
            sc = float(sc_raw)
        except (TypeError, ValueError):
            sc = 0.0
        if sc < min_score:
            continue
        desc = str(item.get("description") or "")
        addr = extract_verified_apply_email(desc)
        if not addr or addr in seen_addrs:
            continue
        job_url = str(item.get("job_url") or "")
        key = dedup_key(addr, job_url)
        if key in already_sent_keys:
            continue
        seen_addrs.add(addr)
        out.append(
            {
                "key": key,
                "email": addr,
                "score": sc,
                "company": str(item.get("company") or "Hiring Team"),
                "title": str(item.get("title") or "Engineering Role"),
                "job_url": job_url,
            }
        )
    out.sort(key=lambda x: x["score"], reverse=True)
    return out[:remaining_quota]


def build_application_body(cand: dict[str, Any], reply_to: str) -> tuple[str, str]:
    subject = f"Application: {cand['title']} — Emirhan Kaya"
    body = (
        f"Hello {cand['company']} Hiring Team,\n\n"
        f"I am writing to apply for the {cand['title']} position ({cand['job_url']}).\n\n"
        f"I am a senior Electrical & Electronics Engineering student focusing on Python, AI-native automation, "
        f"FastAPI/backend systems, and production API integrations. You can review my public engineering portfolio "
        f"and CI-verified projects on GitHub: https://github.com/emirhankaya-AFK\n\n"
        f"I would be glad to share my full CV and discuss how I can contribute to your team.\n"
        f"Direct contact / Reply-To: {reply_to}\n\n"
        f"Best regards,\n"
        f"Emirhan Kaya\n"
        f"GitHub: https://github.com/emirhankaya-AFK"
    )
    return subject, body


def run_auto_apply(daily_limit: int = 3, min_score: float = 80.0) -> dict[str, Any]:
    import psycopg

    db_url = os.environ["DATABASE_URL"]
    webhook = os.environ["GMAIL_WEBHOOK_URL"].strip()
    token = os.environ.get("GMAIL_WEBHOOK_TOKEN", "").strip()
    reply_to = os.environ.get("CAREERHUNTER_APPLICATION_REPLY_TO", "emirhankaya979@gmail.com").strip()
    today_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    slot_name = "auto_apply_email"

    with psycopg.connect(db_url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT started_at, jobs_processed, error FROM runs WHERE slot = %s AND status = 'sent'",
                (slot_name,),
            )
            past_runs = cur.fetchall()
            sent_today = 0
            already_keys: set[str] = set()
            already_addrs: set[str] = set()
            for started_at, count, meta_raw in past_runs:
                if str(started_at or "").startswith(today_utc):
                    sent_today += int(count or 0)
                if meta_raw:
                    try:
                        meta = json.loads(meta_raw)
                        for k in meta.get("sent_keys", []):
                            already_keys.add(str(k))
                        for a in meta.get("sent_emails", []):
                            already_addrs.add(str(a).lower())
                    except Exception:
                        pass

            remaining = max(0, daily_limit - sent_today)
            if remaining == 0:
                print(f"Auto-apply daily quota reached ({sent_today}/{daily_limit}); skipping.")
                return {"status": "quota_reached", "sent_today": sent_today, "sent_now": 0}

            cur.execute("SELECT payload FROM jobs")
            raw_payloads = [row[0] for row in cur.fetchall()]

    chosen = select_apply_candidates(raw_payloads, already_keys, already_addrs, remaining, min_score=min_score)
    if not chosen:
        print(f"No new {min_score:.0f}+ apply-by-email jobs found (sent_today={sent_today}/{daily_limit}).")
        return {"status": "no_candidates", "sent_today": sent_today, "sent_now": 0}

    sent_keys, sent_emails = [], []
    for cand in chosen:
        subject, body = build_application_body(cand, reply_to=reply_to)
        payload = json.dumps({"token": token, "to": cand["email"], "subject": subject, "body": body}).encode("utf-8")
        try:
            post_with_retry(webhook, payload, attempts=3)
            sent_keys.append(cand["key"])
            sent_emails.append(cand["email"])
            print(f"AUTO_APPLY_SENT: {cand['company']} | {cand['title']} | score={cand['score']:.0f}")
        except Exception as exc:
            print(f"AUTO_APPLY_FAILED: {cand['company']} | {exc}")

    if sent_keys:
        now_iso = datetime.now(timezone.utc).isoformat()
        meta_json = json.dumps({"sent_keys": sent_keys, "sent_emails": sent_emails})
        with psycopg.connect(db_url) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO runs (slot, started_at, finished_at, jobs_processed, jobs_new, jobs_closed, llm_calls, llm_tokens, llm_cost_usd, status, error)
                    VALUES (%s, %s, %s, %s, %s, 0, 0, 0, 0.0, 'sent', %s)
                    """,
                    (slot_name, now_iso, now_iso, len(sent_keys), len(sent_keys), meta_json),
                )
            conn.commit()

    return {"status": "sent" if sent_keys else "failed", "sent_now": len(sent_keys), "sent_today": sent_today + len(sent_keys)}


if __name__ == "__main__":
    run_auto_apply()
