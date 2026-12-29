"""Production-grade bounded HTTPS Webhook email digest for CareerHunter AI:
- True daily cap (default 5 jobs/day UTC) persisted in PostgreSQL
- Strict deduplication (never resends a previously sent job)
- Safe retry with exponential backoff (only marks sent on HTTP 2xx)
"""
from __future__ import annotations

import hashlib
import json
import os
import time
import urllib.request
from datetime import datetime, timezone
from typing import Any, Callable


def job_dedup_key(item: dict[str, Any]) -> str:
    raw = str(item.get("job_url") or f"{item.get('company', '')}|{item.get('title', '')}").strip().lower()
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def select_candidates(
    raw_payloads: list[Any],
    already_sent_keys: set[str],
    remaining_quota: int,
    min_score: float = 85.0,
) -> list[dict[str, Any]]:
    if remaining_quota <= 0:
        return []
    candidates: list[dict[str, Any]] = []
    seen_local: set[str] = set()
    for p in raw_payloads:
        item = p if isinstance(p, dict) else json.loads(p)
        sc_raw = item.get("fit_score") or item.get("match_score") or item.get("score") or 0
        try:
            sc = float(sc_raw)
        except (TypeError, ValueError):
            sc = 0.0
        if sc < min_score:
            continue
        key = job_dedup_key(item)
        if key in already_sent_keys or key in seen_local:
            continue
        seen_local.add(key)
        candidates.append(
            {
                "key": key,
                "score": sc,
                "company": str(item.get("company") or ""),
                "title": str(item.get("title") or ""),
                "job_url": str(item.get("job_url") or ""),
            }
        )
    candidates.sort(key=lambda x: x["score"], reverse=True)
    return candidates[:remaining_quota]


def post_with_retry(
    webhook_url: str,
    payload_bytes: bytes,
    attempts: int = 3,
    backoff_seconds: tuple[float, ...] = (2.0, 5.0),
    opener: Callable[..., Any] | None = None,
) -> int:
    open_fn = opener or urllib.request.urlopen
    last_exc: Exception | None = None
    for idx in range(attempts):
        try:
            req = urllib.request.Request(
                webhook_url,
                data=payload_bytes,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with open_fn(req, timeout=20) as resp:
                status = int(getattr(resp, "status", 200))
                if 200 <= status < 300:
                    return status
                raise RuntimeError(f"Webhook returned HTTP {status}")
        except Exception as exc:
            last_exc = exc
            if idx < attempts - 1:
                delay = backoff_seconds[min(idx, len(backoff_seconds) - 1)]
                if delay > 0:
                    time.sleep(delay)
    raise last_exc or RuntimeError("Webhook failed after retries")


def run_digest(daily_limit: int = 5, min_score: float = 85.0) -> dict[str, Any]:
    import psycopg

    db_url = os.environ["DATABASE_URL"]
    webhook = os.environ["GMAIL_WEBHOOK_URL"].strip()
    token = os.environ.get("GMAIL_WEBHOOK_TOKEN", "").strip()
    to_addr = os.environ["CAREERHUNTER_GMAIL_SELF_TEST_ACCOUNT"].strip()
    today_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    slot_name = "owner_webhook_digest"
    with psycopg.connect(db_url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT started_at, jobs_processed, error FROM runs WHERE slot = %s AND status = 'sent'",
                (slot_name,),
            )
            past_runs = cur.fetchall()
            sent_today = 0
            already_sent: set[str] = set()
            for started_at, count, meta_raw in past_runs:
                if str(started_at or "").startswith(today_utc):
                    sent_today += int(count or 0)
                if meta_raw:
                    try:
                        meta = json.loads(meta_raw)
                        for k in meta.get("sent_keys", []):
                            already_sent.add(str(k))
                    except Exception:
                        pass

            remaining = max(0, daily_limit - sent_today)
            if remaining == 0:
                print(f"Daily quota reached ({sent_today}/{daily_limit}); skipping.")
                return {"status": "quota_reached", "sent_today": sent_today, "sent_now": 0}

            # The owner digest uses only these six fields. Project on the
            # server before transferring rows so descriptions are never downloaded.
            # Keep JSON (not JSONB) to preserve numeric lexemes, nested object order,
            # duplicate keys and missing-vs-null behavior in the Python selector.
            # Pass through legacy non-objects/nonstandard JSON or values PostgreSQL
            # cannot safely expand, leaving the original Python behavior intact.
            cur.execute("""
                SELECT CASE
                    WHEN payload IS JSON OBJECT AND pg_input_is_valid(payload, 'jsonb')
                    THEN COALESCE((
                        SELECT json_object_agg(item.key, item.value ORDER BY item.ordinality)::text
                        FROM json_each(payload::json) WITH ORDINALITY
                            AS item(key, value, ordinality)
                        WHERE item.key IN (
                            'fit_score', 'match_score', 'score', 'company', 'title', 'job_url'
                        )
                    ), '{}')
                    ELSE payload
                END AS payload
                FROM jobs
            """)
            raw_payloads = [row[0] for row in cur.fetchall()]

    chosen = select_candidates(raw_payloads, already_sent, remaining, min_score=min_score)
    if not chosen:
        print(f"No unsent {min_score}+ matches (sent_today={sent_today}/{daily_limit}).")
        return {"status": "no_new_matches", "sent_today": sent_today, "sent_now": 0}

    lines = [f"- [{c['score']:.0f}] {c['company']} — {c['title']}\n  {c['job_url']}" for c in chosen]
    body = f"CareerHunter AI — Yuksek Skorlu ({min_score:.0f}+) Yeni Ilanlar ({len(chosen)} adet | Gunluk kota: {sent_today + len(chosen)}/{daily_limit}):\n\n" + "\n\n".join(lines)
    payload = json.dumps(
        {
            "token": token,
            "to": to_addr,
            "subject": f"[CareerHunter AI] {len(chosen)} Yeni {min_score:.0f}+ Eslesme ({today_utc})",
            "body": body,
        }
    ).encode("utf-8")

    http_status = post_with_retry(webhook, payload, attempts=3)
    now_iso = datetime.now(timezone.utc).isoformat()
    meta_json = json.dumps({"sent_keys": [c["key"] for c in chosen]})
    with psycopg.connect(db_url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO runs (slot, started_at, finished_at, jobs_processed, jobs_new, jobs_closed, llm_calls, llm_tokens, llm_cost_usd, status, error)
                VALUES (%s, %s, %s, %s, %s, 0, 0, 0, 0.0, 'sent', %s)
                """,
                (slot_name, now_iso, now_iso, len(chosen), len(chosen), meta_json),
            )
        conn.commit()

    print(f"HTTPS Webhook HTTP: {http_status} | sent_now={len(chosen)} | sent_today={sent_today + len(chosen)}/{daily_limit}")
    return {"status": "sent", "http_status": http_status, "sent_now": len(chosen), "sent_today": sent_today + len(chosen)}


if __name__ == "__main__":
    run_digest()
