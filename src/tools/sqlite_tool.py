"""Read-only SQLite forensic query tool with automatic primary-key citation formatting."""

from __future__ import annotations

import re
import sqlite3
from typing import Any

from src.config import DB_PATH, SQLITE_PRIMARY_KEYS

_FORBIDDEN_SQL = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|REPLACE|TRUNCATE|ATTACH|DETACH|PRAGMA|VACUUM|REINDEX)\b",
    re.IGNORECASE,
)


def get_sqlite_schema_summary() -> str:
    """Return compact schema description of all tables in mwi_enterprise.db."""
    conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    try:
        tables = [
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
            ).fetchall()
        ]
        lines = []
        for t in tables:
            cols = conn.execute(f"PRAGMA table_info({t})").fetchall()
            col_desc = ", ".join(
                f"{c[1]} ({c[2]}{' PK' if c[5] else ''})" for c in cols
            )
            cnt = conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            lines.append(f"- {t} [{cnt} rows]: {col_desc}")
        return "\n".join(lines)
    finally:
        conn.close()


def _detect_pk_citations(
    columns: list[str], row_dict: dict[str, Any], sql_text: str = ""
) -> list[str]:
    """Infer valid [SQL: table:pk] citations from row columns and queried tables."""
    cites: list[str] = []
    seen: set[str] = set()
    sql_low = sql_text.lower()
    # Direct primary key column matches
    pk_to_tables: dict[str, list[str]] = {}
    for tbl, pk in SQLITE_PRIMARY_KEYS.items():
        pk_to_tables.setdefault(pk, []).append(tbl)

    for col in columns:
        val = row_dict.get(col)
        if val is None or val == "":
            continue
        if col in pk_to_tables:
            candidate_tables = pk_to_tables[col]
            if len(candidate_tables) > 1:
                matched = [t for t in candidate_tables if re.search(rf"\b{t}\b", sql_low)]
                target_tables = matched if matched else ["creators" if col == "creator_id" else candidate_tables[0]]
            else:
                target_tables = candidate_tables
            for tbl in target_tables:
                cite = f"[SQL: {tbl}:{val}]"
                if cite not in seen:
                    seen.add(cite)
                    cites.append(cite)
        elif col in {"approved_by", "analyst_id", "owner_id", "lead_emp_id", "manager_id", "updated_by"}:
            if isinstance(val, str) and val.startswith("EMP-"):
                cite = f"[SQL: employees:{val}]"
                if cite not in seen:
                    seen.add(cite)
                    cites.append(cite)
    return cites


def query_sqlite_db(sql: str, max_rows: int = 40) -> dict[str, Any]:
    """Execute a read-only SELECT/WITH SQLite query and return rows with [SQL: table:pk] tags."""
    cleaned = sql.strip().rstrip(";")
    if not cleaned:
        return {"error": "SQL query is empty."}
    if ";" in cleaned:
        return {"error": "Multiple SQL statements are not allowed."}
    if not re.match(r"^(SELECT|WITH)\b", cleaned, re.IGNORECASE):
        return {"error": "Only SELECT or WITH read-only queries are allowed."}
    if _FORBIDDEN_SQL.search(cleaned):
        return {"error": "Forbidden write/admin SQL keyword detected."}

    max_rows = max(1, min(int(max_rows or 40), 100))
    conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        cur = conn.execute(cleaned)
        columns = [d[0] for d in cur.description] if cur.description else []
        fetched = cur.fetchmany(max_rows + 1)
        truncated = len(fetched) > max_rows
        rows_raw = fetched[:max_rows]

        rows: list[dict[str, Any]] = []
        citations: list[str] = []
        seen_cites: set[str] = set()
        evidence_items: list[dict[str, Any]] = []

        for r in rows_raw:
            row_dict = {k: r[k] for k in columns}
            row_cites = _detect_pk_citations(columns, row_dict, sql_text=cleaned)
            if row_cites:
                row_dict["_citations"] = row_cites
            for c in row_cites:
                if c not in seen_cites:
                    seen_cites.add(c)
                    citations.append(c)
                    evidence_items.append(
                        {
                            "citation": c,
                            "source_type": "sql",
                            "title": c,
                            "excerpt": ", ".join(f"{k}={v}" for k, v in row_dict.items() if k != "_citations"),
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
        err_msg = f"SQLite query error: {exc}"
        if "no such column" in str(exc).lower():
            err_msg += " | Check exact table columns:\n" + get_sqlite_schema_summary()
        return {"error": err_msg}
    finally:
        conn.close()
