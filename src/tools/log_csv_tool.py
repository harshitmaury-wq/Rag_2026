"""DuckDB analytics over CSV/JSON logs and exact line-indexed scanning over raw .log files."""

from __future__ import annotations

import re
from typing import Any

import duckdb

from src.config import DUCKDB_PATH, LOGS_DIR
from src.ingestion.indexer import ensure_offline_indices

_FORBIDDEN_SQL = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|REPLACE|TRUNCATE|ATTACH|DETACH|COPY|EXPORT|IMPORT|CALL)\b",
    re.IGNORECASE,
)

LOG_FILES = [
    "auth_access.log",
    "cloud_acl_audit.json",
    "gifting_events.csv",
    "moderation_audit.log",
    "payment_gateway.csv",
    "rtmp_ingest.log",
]

_DUCKDB_SOURCE_MAP = {
    "gifting_events": "gifting_events.csv",
    "payment_gateway": "payment_gateway.csv",
    "cloud_acl_audit": "cloud_acl_audit.json",
}

_TS_PREFIX = re.compile(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z)")


def get_duckdb_schema_summary() -> str:
    return (
        "- gifting_events (from gifting_events.csv, 10000 rows): "
        "line_number INTEGER, timestamp_utc VARCHAR, viewer_id VARCHAR, viewer_created_at VARCHAR, "
        "viewer_ip VARCHAR, creator_id VARCHAR, item_type VARCHAR, amount_inr DOUBLE\n"
        "- payment_gateway (from payment_gateway.csv, 10000 rows): "
        "line_number INTEGER, timestamp_utc VARCHAR, txn_id VARCHAR, gateway_ref VARCHAR, "
        "event_type VARCHAR, amount_inr DOUBLE, status VARCHAR, error_code VARCHAR\n"
        "- cloud_acl_audit (from cloud_acl_audit.json, 8000 rows): "
        "line_number INTEGER, timestamp_utc VARCHAR, actor_ip VARCHAR, resource VARCHAR, "
        "action VARCHAR, status VARCHAR, details VARCHAR"
    )


def query_logs_duckdb(sql: str, source_file_hint: str = "", max_rows: int = 40) -> dict[str, Any]:
    """Run read-only DuckDB SQL over gifting_events, payment_gateway, and cloud_acl_audit."""
    ensure_offline_indices()
    cleaned = sql.strip().rstrip(";")
    if not cleaned:
        return {"error": "DuckDB SQL query is empty."}
    if ";" in cleaned:
        return {"error": "Multiple SQL statements are not allowed."}
    if not re.match(r"^(SELECT|WITH)\b", cleaned, re.IGNORECASE):
        return {"error": "Only SELECT or WITH read-only queries are allowed."}
    if _FORBIDDEN_SQL.search(cleaned):
        return {"error": "Forbidden write/admin SQL keyword detected."}

    # Infer which log filename to attach to line_number citations
    inferred_file = source_file_hint.strip()
    if not inferred_file:
        low = cleaned.lower()
        matches = [fname for tbl, fname in _DUCKDB_SOURCE_MAP.items() if tbl in low]
        if len(matches) == 1:
            inferred_file = matches[0]

    max_rows = max(1, min(int(max_rows or 40), 100))
    con = duckdb.connect(str(DUCKDB_PATH), read_only=True)
    try:
        rel = con.execute(cleaned)
        columns = [d[0] for d in rel.description] if rel.description else []
        fetched = rel.fetchmany(max_rows + 1)
        truncated = len(fetched) > max_rows
        rows_raw = fetched[:max_rows]

        rows: list[dict[str, Any]] = []
        citations: list[str] = []
        seen_cites: set[str] = set()
        evidence_items: list[dict[str, Any]] = []

        for tup in rows_raw:
            row_dict = {col: val for col, val in zip(columns, tup)}
            ln = row_dict.get("line_number")
            if ln is not None and inferred_file:
                cite = f"[LOG: {inferred_file}:{int(ln)}]"
                row_dict["_citation"] = cite
                if cite not in seen_cites:
                    seen_cites.add(cite)
                    citations.append(cite)
                    evidence_items.append(
                        {
                            "citation": cite,
                            "source_type": "log",
                            "title": cite,
                            "timestamp_utc": str(row_dict.get("timestamp_utc", "")),
                            "excerpt": ", ".join(f"{k}={v}" for k, v in row_dict.items() if k != "_citation"),
                        }
                    )
            rows.append(row_dict)

        return {
            "columns": columns,
            "row_count": len(rows),
            "truncated": truncated,
            "rows": rows,
            "citations": citations,
            "evidence_items": evidence_items,
        }
    except Exception as exc:
        return {"error": f"DuckDB query error: {exc}"}
    finally:
        con.close()


def scan_log_file(
    filename: str,
    terms: str = "",
    regex_pattern: str = "",
    start_utc: str = "",
    end_utc: str = "",
    max_lines: int = 40,
) -> dict[str, Any]:
    """Line-indexed scan over any file in logs/ returning exact 1-based [LOG: filename:line] tags."""
    safe_name = filename.strip().split("/")[-1].split("\\")[-1]
    if safe_name not in LOG_FILES:
        return {
            "error": f"Unknown log file '{filename}'. Available files: {', '.join(LOG_FILES)}"
        }

    path = LOGS_DIR / safe_name
    if not path.exists():
        return {"error": f"Log file not found: {safe_name}"}

    term_list = [t.strip().lower() for t in terms.split(",") if t.strip()] if terms else []
    compiled_re = None
    if regex_pattern.strip():
        try:
            compiled_re = re.compile(regex_pattern.strip(), re.IGNORECASE)
        except re.error as exc:
            return {"error": f"Invalid regex pattern: {exc}"}

    max_lines = max(1, min(int(max_lines or 40), 100))
    matches: list[dict[str, Any]] = []
    citations: list[str] = []
    evidence_items: list[dict[str, Any]] = []
    total_matched = 0

    with path.open("r", encoding="utf-8", errors="replace") as f:
        for line_no, raw in enumerate(f, start=1):
            line = raw.rstrip("\r\n")
            if not line:
                continue
            if start_utc or end_utc:
                ts_m = _TS_PREFIX.search(line)
                if not ts_m:
                    continue
                ts = ts_m.group(1)
                if start_utc and ts < start_utc:
                    continue
                if end_utc and ts > end_utc:
                    continue
            low = line.lower()
            if term_list and not all(t in low for t in term_list):
                continue
            if compiled_re and not compiled_re.search(line):
                continue

            total_matched += 1
            if len(matches) < max_lines:
                cite = f"[LOG: {safe_name}:{line_no}]"
                ts_m = _TS_PREFIX.search(line)
                ts_val = ts_m.group(1) if ts_m else ""
                matches.append(
                    {
                        "line_number": line_no,
                        "citation": cite,
                        "timestamp_utc": ts_val,
                        "line": line[:700],
                    }
                )
                citations.append(cite)
                evidence_items.append(
                    {
                        "citation": cite,
                        "source_type": "log",
                        "title": cite,
                        "timestamp_utc": ts_val,
                        "excerpt": line,
                    }
                )

    return {
        "filename": safe_name,
        "total_matched": total_matched,
        "returned": len(matches),
        "truncated": total_matched > len(matches),
        "matches": matches,
        "citations": citations,
        "evidence_items": evidence_items,
    }
