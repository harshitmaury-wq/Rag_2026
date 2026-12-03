"""Central configuration and dataset metadata for MWI Forensic Copilot."""

from __future__ import annotations

import os
from pathlib import Path
from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parent.parent
load_dotenv(ROOT_DIR / ".env", override=False)

DATASET_DIR = ROOT_DIR / "mwi_dataset"
DOCS_DIR = DATASET_DIR / "documents"
EMAILS_DIR = DATASET_DIR / "emails"
EMAIL_ATTACHMENTS_DIR = EMAILS_DIR / "attachments"
SLACK_DIR = DATASET_DIR / "slack"
LOGS_DIR = DATASET_DIR / "logs"
DB_PATH = DATASET_DIR / "database" / "mwi_enterprise.db"

STORAGE_DIR = ROOT_DIR / "storage"
QDRANT_DIR = STORAGE_DIR / "qdrant"
BM25_PATH = STORAGE_DIR / "bm25_index.pkl"
EVIDENCE_STORE_PATH = STORAGE_DIR / "evidence_store.json"
DUCKDB_PATH = STORAGE_DIR / "logs.duckdb"
INDEX_META_PATH = STORAGE_DIR / "index_meta.json"

QDRANT_COLLECTION = "mwi_docs_comms"

DEFAULT_GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
GEMINI_MODELS = [
    "gemini-2.5-flash",
    "gemini-3.5-flash-lite",
    "gemini-3.8-flash",
]
GEMINI_EMBED_MODEL = os.getenv("GEMINI_EMBED_MODEL", "gemini-embedding-001")

# Verified SQLite primary key mapping (checked via PRAGMA table_info)
SQLITE_PRIMARY_KEYS: dict[str, str] = {
    "employees": "emp_id",
    "role_permissions": "perm_id",
    "agencies": "agency_id",
    "creators": "creator_id",
    "channel_status": "creator_id",
    "dmca_strikes": "strike_id",
    "projects": "project_id",
    "transactions": "txn_id",
    "payouts": "payout_id",
    "fraud_overrides": "override_id",
    "incidents": "incident_id",
}

EMBED_BATCH_SIZE = 50  # Safe margin under Gemini's 100-item batch limit
MAX_AGENT_STEPS = 10


def get_gemini_api_key() -> str:
    """Resolve Gemini API key strictly on the backend (.env / env vars / Streamlit secrets)."""
    load_dotenv(ROOT_DIR / ".env", override=False)
    key = os.getenv("GEMINI_API_KEY", "").strip()
    if key:
        return key
    try:
        import streamlit as st
        return str(st.secrets.get("GEMINI_API_KEY", "")).strip()
    except Exception:
        return ""
