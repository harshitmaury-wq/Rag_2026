"""Gemini-powered multi-hop forensic orchestrator."""

from __future__ import annotations

import json
import re
import time
from typing import Any, Callable

from google import genai
from google.genai import types

from src.agent.prompts import build_system_prompt
from src.agent.verifier import verify_citations
from src.config import DEFAULT_GEMINI_MODEL, MAX_AGENT_STEPS, get_gemini_api_key
from src.tools.doc_comms_tool import search_docs_and_comms
from src.tools.entity_tool import resolve_entity
from src.tools.log_csv_tool import query_logs_duckdb, scan_log_file
from src.tools.sqlite_tool import query_sqlite_db

TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "name": "search_docs_and_comms",
        "description": (
            "Search MWI policy PDFs, DOCX guides, runbooks, postmortems, emails, attachments, "
            "and Slack messages using hybrid vector + BM25 search with thread expansion."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Search query including keywords, policy names, or IDs.",
                },
                "source_type": {
                    "type": "string",
                    "description": "Filter by source type: all, doc, email, or slack.",
                    "enum": ["all", "doc", "email", "slack"],
                },
                "top_k": {
                    "type": "integer",
                    "description": "Number of top hits to return (1 to 12).",
                },
                "expand_threads": {
                    "type": "boolean",
                    "description": "Whether to expand full email/Slack thread context.",
                },
            },
            "required": ["query"],
        },
    },
    {
        "name": "query_sqlite_db",
        "description": (
            "Execute a read-only SELECT or WITH SQL query against mwi_enterprise.db "
            "(employees, role_permissions, agencies, creators, channel_status, dmca_strikes, "
            "projects, transactions, payouts, fraud_overrides, incidents)."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "sql": {
                    "type": "string",
                    "description": "Valid SQLite SELECT or WITH query.",
                },
                "max_rows": {
                    "type": "integer",
                    "description": "Maximum rows to return (default 40, max 100).",
                },
            },
            "required": ["sql"],
        },
    },
    {
        "name": "query_logs_duckdb",
        "description": (
            "Execute read-only DuckDB SQL over gifting_events, payment_gateway, and cloud_acl_audit. "
            "Always select line_number for individual rows so exact [LOG: file:line] citations are returned."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "sql": {
                    "type": "string",
                    "description": "Valid DuckDB SELECT or WITH SQL query.",
                },
                "source_file_hint": {
                    "type": "string",
                    "description": "Optional filename hint: gifting_events.csv, payment_gateway.csv, or cloud_acl_audit.json.",
                },
                "max_rows": {
                    "type": "integer",
                    "description": "Maximum rows to return (default 40, max 100).",
                },
            },
            "required": ["sql"],
        },
    },
    {
        "name": "scan_log_file",
        "description": (
            "Scan any log file in logs/ (auth_access.log, cloud_acl_audit.json, gifting_events.csv, "
            "moderation_audit.log, payment_gateway.csv, rtmp_ingest.log) with exact 1-based line numbers."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "filename": {
                    "type": "string",
                    "description": "Exact filename inside logs/.",
                },
                "terms": {
                    "type": "string",
                    "description": "Comma-separated case-insensitive substrings that must all appear on the line.",
                },
                "regex_pattern": {
                    "type": "string",
                    "description": "Optional regex pattern to match on each line.",
                },
                "start_utc": {
                    "type": "string",
                    "description": "Optional inclusive start UTC timestamp (YYYY-MM-DDTHH:MM:SSZ).",
                },
                "end_utc": {
                    "type": "string",
                    "description": "Optional inclusive end UTC timestamp (YYYY-MM-DDTHH:MM:SSZ).",
                },
                "max_lines": {
                    "type": "integer",
                    "description": "Maximum matching lines to return (default 40, max 100).",
                },
            },
            "required": ["filename"],
        },
    },
    {
        "name": "resolve_entity",
        "description": (
            "Cross-reference any entity (EMP-xxx, CR-xxx, AG-xx, TXN-xxx, PAY-xxx, IP address, "
            "creator handle, or bucket name) across SQLite, Emails, Slack, and Logs."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "entity": {
                    "type": "string",
                    "description": "Identifier, IP, handle, or resource string to look up.",
                }
            },
            "required": ["entity"],
        },
    },
]


def _execute_tool(
    name: str, args: dict[str, Any], gemini_api_key: str
) -> dict[str, Any]:
    if name == "search_docs_and_comms":
        return search_docs_and_comms(
            query=str(args.get("query", "")),
            source_type=str(args.get("source_type", "all")),
            top_k=int(args.get("top_k", 8) or 8),
            expand_threads=bool(args.get("expand_threads", True)),
            gemini_api_key=gemini_api_key,
        )
    if name == "query_sqlite_db":
        return query_sqlite_db(
            sql=str(args.get("sql", "")),
            max_rows=int(args.get("max_rows", 40) or 40),
        )
    if name == "query_logs_duckdb":
        return query_logs_duckdb(
            sql=str(args.get("sql", "")),
            source_file_hint=str(args.get("source_file_hint", "")),
            max_rows=int(args.get("max_rows", 40) or 40),
        )
    if name == "scan_log_file":
        return scan_log_file(
            filename=str(args.get("filename", "")),
            terms=str(args.get("terms", "")),
            regex_pattern=str(args.get("regex_pattern", "")),
            start_utc=str(args.get("start_utc", "")),
            end_utc=str(args.get("end_utc", "")),
            max_lines=int(args.get("max_lines", 40) or 40),
        )
    if name == "resolve_entity":
        return resolve_entity(entity=str(args.get("entity", "")))
    return {"error": f"Unknown tool: {name}"}


def _compact_tool_dict(result: dict[str, Any], max_chars: int = 14000) -> dict[str, Any]:
    """Return a valid-JSON-safe compact copy of tool output without UI-only evidence_items."""
    trimmed: dict[str, Any] = {
        k: v for k, v in result.items() if k != "evidence_items"
    }
    if len(json.dumps(trimmed, ensure_ascii=False, default=str)) <= max_chars:
        return trimmed

    compact = dict(trimmed)
    if isinstance(compact.get("results"), list):
        compact_results = []
        for hit in compact["results"][:6]:
            h = dict(hit)
            if isinstance(h.get("excerpt"), str) and len(h["excerpt"]) > 1100:
                h["excerpt"] = h["excerpt"][:1100] + "..."
            if isinstance(h.get("thread_context"), list):
                h["thread_context"] = [
                    {
                        "citation": m.get("citation", ""),
                        "timestamp_utc": m.get("timestamp_utc", ""),
                        "excerpt": str(m.get("excerpt", ""))[:300],
                    }
                    for m in h["thread_context"][:4]
                ]
            compact_results.append(h)
        compact["results"] = compact_results

    for list_key in ("rows", "matches", "email_mentions", "slack_mentions", "sample_log_hits"):
        if isinstance(compact.get(list_key), list) and len(compact[list_key]) > 25:
            compact[list_key] = compact[list_key][:25]
            compact["truncated"] = True

    while len(json.dumps(compact, ensure_ascii=False, default=str)) > max_chars:
        shrunk = False
        for list_key in ("results", "rows", "matches", "email_mentions", "slack_mentions", "sample_log_hits"):
            if isinstance(compact.get(list_key), list) and len(compact[list_key]) > 2:
                compact[list_key] = compact[list_key][:-1]
                compact["truncated"] = True
                shrunk = True
                break
        if not shrunk:
            break
    return compact


def _is_rate_limit_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return any(
        k in msg for k in ("429", "resource_exhausted", "quota", "rate limit", "too many requests")
    )


def _extract_retry_seconds(exc: Exception, default: float = 8.0) -> float:
    msg = str(exc)
    m = re.search(r"retry in (\d+(?:\.\d+)?)s", msg, re.IGNORECASE)
    if m:
        return min(max(float(m.group(1)) + 1.5, 3.0), 65.0)
    return default


def _build_gemini_tools() -> list[types.Tool]:
    decls = [
        types.FunctionDeclaration(
            name=schema["name"],
            description=schema["description"],
            parameters_json_schema=schema["parameters"],
        )
        for schema in TOOL_SCHEMAS
    ]
    return [types.Tool(function_declarations=decls)]


def _run_gemini_loop(
    question: str,
    gemini_api_key: str,
    model_name: str,
    system_prompt: str,
    trace: list[dict[str, Any]],
    collected_citations: set[str],
    evidence_map: dict[str, dict[str, Any]],
    on_step: Callable[[str], None] | None = None,
) -> str:
    client = genai.Client(api_key=gemini_api_key.strip())
    tools = _build_gemini_tools()
    config = types.GenerateContentConfig(
        system_instruction=system_prompt,
        tools=tools,
        temperature=0.1,
    )
    contents: list[Any] = [
        types.Content(role="user", parts=[types.Part.from_text(text=question)])
    ]

    for step_idx in range(1, MAX_AGENT_STEPS + 1):
        resp = None
        last_exc: Exception | None = None
        for attempt in range(3):
            try:
                resp = client.models.generate_content(
                    model=model_name,
                    contents=contents,
                    config=config,
                )
                break
            except Exception as exc:
                last_exc = exc
                if _is_rate_limit_error(exc) and attempt < 2:
                    wait_s = _extract_retry_seconds(exc, default=6.0 * (attempt + 1))
                    if on_step:
                        on_step(f"Gemini free-tier rate limit; waiting {wait_s:.0f}s to continue...")
                    time.sleep(wait_s)
                    continue
                raise
        if resp is None:
            raise last_exc or RuntimeError("Gemini returned empty response.")

        cand_content = resp.candidates[0].content if resp.candidates else None
        if cand_content is None:
            return resp.text or "No response generated."

        contents.append(cand_content)

        fn_calls = [p.function_call for p in (cand_content.parts or []) if p.function_call]
        if not fn_calls:
            return resp.text or "No response text returned."

        response_parts: list[types.Part] = []
        for fc in fn_calls:
            t_name = fc.name
            t_args = dict(fc.args or {})
            if on_step:
                on_step(f"Step {step_idx}: running `{t_name}`...")
            t0 = time.perf_counter()
            raw_res = _execute_tool(t_name, t_args, gemini_api_key=gemini_api_key)
            dt_ms = round((time.perf_counter() - t0) * 1000, 1)

            cites = raw_res.get("citations", [])
            collected_citations.update(cites)
            for ev in raw_res.get("evidence_items", []):
                evidence_map.setdefault(ev["citation"], ev)

            trace.append(
                {
                    "step": step_idx,
                    "tool": t_name,
                    "args": t_args,
                    "duration_ms": dt_ms,
                    "citations_found": len(cites),
                    "error": raw_res.get("error", ""),
                    "preview": json.dumps(
                        _compact_tool_dict(raw_res, max_chars=2000),
                        ensure_ascii=False,
                        default=str,
                    )[:600],
                }
            )
            llm_payload = _compact_tool_dict(raw_res, max_chars=14000) if not raw_res.get("error") else raw_res
            response_parts.append(
                types.Part.from_function_response(
                    name=t_name,
                    response={"result": llm_payload},
                )
            )
        contents.append(types.Content(role="user", parts=response_parts))

    contents.append(
        types.Content(
            role="user",
            parts=[
                types.Part.from_text(
                    text="Synthesize your final investigation answer now using only verified tool evidence and exact citations."
                )
            ],
        )
    )
    final_resp = client.models.generate_content(
        model=model_name,
        contents=contents,
        config=types.GenerateContentConfig(system_instruction=system_prompt, temperature=0.1),
    )
    return final_resp.text or "Investigation reached max steps without final summary."


def run_investigation(
    question: str,
    gemini_api_key: str = "",
    gemini_model: str = DEFAULT_GEMINI_MODEL,
    on_step: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Run a multi-hop forensic investigation with Gemini (auto-fallback to 3.5-flash-lite on 429)."""
    g_key = (gemini_api_key or get_gemini_api_key()).strip()
    if not g_key:
        raise ValueError("GEMINI_API_KEY is not configured in the backend `.env` file.")

    system_prompt = build_system_prompt()
    trace: list[dict[str, Any]] = []
    collected_citations: set[str] = set()
    evidence_map: dict[str, dict[str, Any]] = {}

    model_used = gemini_model
    fallback_reason = ""
    try:
        answer = _run_gemini_loop(
            question, g_key, gemini_model, system_prompt,
            trace, collected_citations, evidence_map, on_step,
        )
    except Exception as exc:
        if _is_rate_limit_error(exc) and gemini_model != "gemini-3.5-flash-lite":
            fallback_reason = f"`{gemini_model}` hit rate limit; switched to `gemini-3.5-flash-lite`."
            if on_step:
                on_step(fallback_reason)
            trace.clear()
            collected_citations.clear()
            evidence_map.clear()
            model_used = "gemini-3.5-flash-lite"
            answer = _run_gemini_loop(
                question, g_key, model_used, system_prompt,
                trace, collected_citations, evidence_map, on_step,
            )
        else:
            raise

    verification = verify_citations(answer, collected_citations)

    cited_set = set(verification["verified_citations"])
    evidence_list = sorted(
        evidence_map.values(),
        key=lambda ev: (0 if ev["citation"] in cited_set else 1, ev["citation"]),
    )

    timeline = [
        {
            "timestamp_utc": ev["timestamp_utc"],
            "citation": ev["citation"],
            "source_type": ev["source_type"],
            "title": ev["title"],
            "excerpt": ev["excerpt"][:280],
        }
        for ev in evidence_list
        if ev.get("timestamp_utc")
    ]
    timeline.sort(key=lambda x: x["timestamp_utc"])

    return {
        "question": question,
        "answer": answer,
        "model_used": model_used,
        "fallback_reason": fallback_reason,
        "trace": trace,
        "evidence": evidence_list,
        "timeline": timeline,
        "verification": verification,
    }
