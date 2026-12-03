"""Cross-source entity resolution tool across SQLite, Emails, Slack, and Logs."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from src.config import DB_PATH, EMAILS_DIR, LOGS_DIR, SLACK_DIR
from src.tools.log_csv_tool import LOG_FILES


def resolve_entity(entity: str) -> dict[str, Any]:
    """Cross-reference an EMP-xxx, CR-xxx, IP, TXN-xxx, PAY-xxx, handle, or bucket across all sources."""
    target = entity.strip()
    if not target:
        return {"error": "Entity query cannot be empty."}

    dossier: dict[str, Any] = {
        "entity": target,
        "sqlite_matches": {},
        "email_mentions": [],
        "slack_mentions": [],
        "log_hit_counts": {},
        "sample_log_hits": [],
        "citations": [],
        "evidence_items": [],
    }
    citations: list[str] = []
    seen_cites: set[str] = set()

    def add_ev(cite: str, src_type: str, title: str, excerpt: str, ts: str = "") -> None:
        if cite not in seen_cites:
            seen_cites.add(cite)
            citations.append(cite)
            dossier["evidence_items"].append(
                {
                    "citation": cite,
                    "source_type": src_type,
                    "title": title,
                    "timestamp_utc": ts,
                    "excerpt": excerpt,
                }
            )

    # 1. SQLite targeted checks
    conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        like_pat = f"%{target}%"
        queries = [
            (
                "employees",
                "emp_id",
                "SELECT * FROM employees WHERE emp_id=? OR workstation_ip=? OR email LIKE ? OR name LIKE ? LIMIT 10",
                (target, target, like_pat, like_pat),
            ),
            (
                "role_permissions",
                "perm_id",
                "SELECT * FROM role_permissions WHERE emp_id=? LIMIT 15",
                (target,),
            ),
            (
                "creators",
                "creator_id",
                "SELECT * FROM creators WHERE creator_id=? OR handle LIKE ? OR agency_id=? LIMIT 10",
                (target, like_pat, target),
            ),
            (
                "channel_status",
                "creator_id",
                "SELECT * FROM channel_status WHERE creator_id=? OR updated_by=? LIMIT 10",
                (target, target),
            ),
            (
                "payouts",
                "payout_id",
                "SELECT * FROM payouts WHERE payout_id=? OR creator_id=? OR approved_by=? LIMIT 15",
                (target, target, target),
            ),
            (
                "transactions",
                "txn_id",
                "SELECT * FROM transactions WHERE txn_id=? OR creator_id=? OR viewer_id=? LIMIT 15",
                (target, target, target),
            ),
            (
                "dmca_strikes",
                "strike_id",
                "SELECT * FROM dmca_strikes WHERE strike_id=? OR creator_id=? OR claimant LIKE ? LIMIT 10",
                (target, target, like_pat),
            ),
            (
                "fraud_overrides",
                "override_id",
                "SELECT * FROM fraud_overrides WHERE override_id=? OR creator_id=? OR analyst_id=? LIMIT 10",
                (target, target, target),
            ),
            (
                "incidents",
                "incident_id",
                "SELECT * FROM incidents WHERE incident_id=? OR owner_id=? OR title LIKE ? LIMIT 10",
                (target, target, like_pat),
            ),
        ]
        for tbl, pk_col, sql, params in queries:
            rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
            if rows:
                dossier["sqlite_matches"][tbl] = rows
                for r in rows:
                    cite = f"[SQL: {tbl}:{r[pk_col]}]"
                    add_ev(cite, "sql", cite, ", ".join(f"{k}={v}" for k, v in r.items()))
    finally:
        conn.close()

    low_target = target.lower()

    # 2. Email mentions
    emails_file = EMAILS_DIR / "emails.json"
    if emails_file.exists():
        for em in json.loads(emails_file.read_text(encoding="utf-8")):
            blob = f"{em.get('sender','')} {' '.join(em.get('recipients',[]))} {em.get('subject','')} {em.get('body','')}".lower()
            if low_target in blob:
                cite = f"[EMAIL: {em['email_id']}]"
                dossier["email_mentions"].append(
                    {
                        "citation": cite,
                        "timestamp_utc": em.get("timestamp_utc", ""),
                        "sender": em.get("sender", ""),
                        "subject": em.get("subject", ""),
                    }
                )
                add_ev(
                    cite,
                    "email",
                    f"{em['email_id']}: {em.get('subject', '')}",
                    em.get("body", "")[:1200],
                    em.get("timestamp_utc", ""),
                )
                if len(dossier["email_mentions"]) >= 8:
                    break

    # 3. Slack mentions
    slack_file = SLACK_DIR / "messages.json"
    if slack_file.exists():
        for msg in json.loads(slack_file.read_text(encoding="utf-8")):
            blob = f"{msg.get('emp_id','')} {msg.get('channel_name','')} {msg.get('text','')}".lower()
            if low_target in blob:
                cite = f"[SLACK: {msg['message_id']}]"
                dossier["slack_mentions"].append(
                    {
                        "citation": cite,
                        "timestamp_utc": msg.get("timestamp_utc", ""),
                        "channel": msg.get("channel_name", ""),
                        "emp_id": msg.get("emp_id", ""),
                        "text": msg.get("text", "")[:240],
                    }
                )
                add_ev(
                    cite,
                    "slack",
                    f"{msg['message_id']} in {msg.get('channel_name', '')}",
                    msg.get("text", ""),
                    msg.get("timestamp_utc", ""),
                )
                if len(dossier["slack_mentions"]) >= 10:
                    break

    # 4. Log line counts + up to 3 sample hits per log file
    for fname in LOG_FILES:
        fpath = LOGS_DIR / fname
        if not fpath.exists():
            continue
        count = 0
        samples = []
        with fpath.open("r", encoding="utf-8", errors="replace") as f:
            for line_no, raw in enumerate(f, start=1):
                if low_target in raw.lower():
                    count += 1
                    if len(samples) < 3:
                        cite = f"[LOG: {fname}:{line_no}]"
                        line_txt = raw.strip()
                        samples.append({"citation": cite, "line": line_txt[:400]})
                        add_ev(cite, "log", cite, line_txt)
        if count > 0:
            dossier["log_hit_counts"][fname] = count
            dossier["sample_log_hits"].extend(samples)

    dossier["citations"] = citations
    return dossier
