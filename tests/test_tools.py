"""Offline test suite for MWI Forensic Copilot (zero external API calls required)."""

from __future__ import annotations

import pytest

from src.agent.prompts import build_system_prompt
from src.agent.verifier import verify_citations
from src.ingestion.indexer import build_offline_indices, get_index_status
from src.ingestion.parsers import parse_all_sources
from src.tools.doc_comms_tool import search_docs_and_comms
from src.tools.entity_tool import resolve_entity
from src.tools.log_csv_tool import query_logs_duckdb, scan_log_file
from src.tools.sqlite_tool import query_sqlite_db


@pytest.fixture(scope="module", autouse=True)
def ensure_indices():
    build_offline_indices()


def test_parsers_cover_all_modalities():
    chunks = parse_all_sources()
    source_types = {c.source_type for c in chunks}
    assert source_types == {"doc", "email", "slack"}
    assert sum(1 for c in chunks if c.source_type == "email") == 200
    assert sum(1 for c in chunks if c.source_type == "slack") == 650
    assert sum(1 for c in chunks if c.source_type == "doc") > 50


def test_index_status_offline_ready():
    status = get_index_status()
    assert status["offline_ready"] is True
    assert status["total_chunks"] > 900
    assert status["duckdb_rows"]["cloud_acl_audit"] == 8000
    assert status["duckdb_rows"]["gifting_events"] == 10000
    assert status["duckdb_rows"]["payment_gateway"] == 10000


def test_sqlite_readonly_and_quiz1_chain():
    # Reject write queries
    bad = query_sqlite_db("DELETE FROM payouts WHERE payout_id='PAY-8801'")
    assert "error" in bad

    # Verify Q1 SQLite facts
    res = query_sqlite_db(
        """
        SELECT c.creator_id, c.handle, c.kyc_status, p.payout_id, p.gross_inr, p.net_inr,
               p.approved_by, e.name AS approver_name
        FROM payouts p
        JOIN creators c ON p.creator_id = c.creator_id
        LEFT JOIN employees e ON p.approved_by = e.emp_id
        WHERE p.status = 'PAID' AND (c.kyc_status != 'VERIFIED' OR c.watch_hours_q3 < 10000)
        ORDER BY p.net_inr DESC
        LIMIT 5
        """
    )
    assert "error" not in res
    assert res["row_count"] >= 1
    top = res["rows"][0]
    assert top["creator_id"] == "CR-208"
    assert top["payout_id"] == "PAY-8801"
    assert top["approved_by"] == "EMP-040"
    assert "[SQL: payouts:PAY-8801]" in res["citations"]
    assert "[SQL: creators:CR-208]" in res["citations"]
    assert "[SQL: employees:EMP-040]" in res["citations"]

    cs_res = query_sqlite_db("SELECT creator_id, strike_count FROM channel_status WHERE creator_id='CR-512'")
    assert "[SQL: channel_status:CR-512]" in cs_res["citations"]


def test_duckdb_exact_line_numbers_and_quiz2_chain():
    # Reject write queries
    bad = query_logs_duckdb("DROP TABLE cloud_acl_audit")
    assert "error" in bad

    # Verify Q2 ACL change + exposed files with exact physical line numbers
    res = query_logs_duckdb(
        """
        SELECT line_number, timestamp_utc, actor_ip, resource, action, details
        FROM cloud_acl_audit
        WHERE resource LIKE '%mwi-staging-webrtc-sdk-01%'
          AND (action = 'PUT_BUCKET_ACL' OR details LIKE '%Anonymous%')
        ORDER BY line_number ASC
        LIMIT 10
        """
    )
    assert "error" not in res
    assert res["row_count"] >= 3
    assert res["rows"][0]["line_number"] == 7108
    assert "[LOG: cloud_acl_audit.json:7108]" in res["citations"]
    assert "[LOG: cloud_acl_audit.json:7219]" in res["citations"]


def test_log_scanner_mixed_formats():
    # auth_access.log contains both [AUTH] key-value lines and vpn-gw-01 syslog lines
    kv_res = scan_log_file("auth_access.log", terms="EMP-027,GIT_SSH")
    assert kv_res["total_matched"] >= 1
    assert kv_res["matches"][0]["line_number"] == 1

    syslog_res = scan_log_file("auth_access.log", terms="vpn-gw-01,EMP-020")
    assert syslog_res["total_matched"] >= 1
    assert syslog_res["matches"][0]["line_number"] == 3


def test_bm25_doc_search_and_thread_expansion():
    doc_res = search_docs_and_comms(
        "STD-SEC-004 public-read BlockPublicAcls object storage",
        source_type="doc",
        top_k=5,
    )
    assert doc_res["hit_count"] >= 1
    assert any("Cloud_Configuration_Standard.pdf" in c for c in doc_res["citations"])

    email_res = search_docs_and_comms(
        "PRJ-05 Partner Onboarding 10000 watch hours VERIFIED KYC",
        source_type="email",
        top_k=3,
        expand_threads=True,
    )
    assert email_res["hit_count"] >= 1
    assert "[EMAIL: EM-0001]" in email_res["citations"]


def test_entity_resolver_cross_source():
    dossier = resolve_entity("EMP-087")
    assert dossier["sqlite_matches"]["employees"][0]["workstation_ip"] == "10.42.8.87"
    assert len(dossier["citations"]) >= 1


def test_system_prompt_and_verifier():
    prompt = build_system_prompt()
    assert "mwi_enterprise.db" in prompt
    assert "cloud_acl_audit" in prompt

    ver = verify_citations(
        "Approved by Priya [SQL: employees:EMP-040, DOC: Cloud_Configuration_Standard.pdf#p2].",
        {"[SQL: employees:EMP-040]"},
    )
    assert ver["verified_count"] == 1
    assert ver["unverified_count"] == 1
    assert ver["grounding_pct"] == 50.0
