"""Offline BM25 + DuckDB + Evidence Store builder and Batched Gemini Qdrant vector indexer."""

from __future__ import annotations

import atexit
import csv
import json
import pickle
import re
import shutil
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

import duckdb
import pandas as pd
from google import genai
from qdrant_client import QdrantClient
from qdrant_client.models import Distance, PointStruct, VectorParams
from rank_bm25 import BM25Okapi

from src.config import (
    BM25_PATH,
    DUCKDB_PATH,
    EMBED_BATCH_SIZE,
    EVIDENCE_STORE_PATH,
    GEMINI_EMBED_MODEL,
    INDEX_META_PATH,
    LOGS_DIR,
    QDRANT_COLLECTION,
    QDRANT_DIR,
    STORAGE_DIR,
    get_gemini_api_key,
)
from src.ingestion.parsers import ChunkRecord, parse_all_sources

_QDRANT_LOCK = threading.Lock()
_QDRANT_CLIENT: QdrantClient | None = None


def tokenize_for_bm25(text: str) -> list[str]:
    """Tokenize preserving hyphenated IDs (CR-208, EMP-040, STD-SEC-004), IPs, and words."""
    lowered = text.lower()
    raw_tokens = re.findall(r"[a-z0-9][a-z0-9._:/-]*", lowered)
    tokens: list[str] = []
    for tok in raw_tokens:
        tokens.append(tok)
        if any(sep in tok for sep in ("-", "_", ".", ":", "/")):
            parts = [p for p in re.split(r"[-_.:/]+", tok) if p]
            if len(parts) > 1:
                tokens.extend(parts)
    return tokens


def get_qdrant_client() -> QdrantClient | None:
    """Thread-safe singleton Qdrant local-disk client to avoid Streamlit file-lock collisions."""
    global _QDRANT_CLIENT
    with _QDRANT_LOCK:
        if _QDRANT_CLIENT is None and QDRANT_DIR.exists():
            _QDRANT_CLIENT = QdrantClient(path=str(QDRANT_DIR))
        return _QDRANT_CLIENT


def close_qdrant_client() -> None:
    """Close cached Qdrant client cleanly before rebuilding vectors or shutdown."""
    global _QDRANT_CLIENT
    with _QDRANT_LOCK:
        if _QDRANT_CLIENT is not None:
            try:
                _QDRANT_CLIENT.close()
            except Exception:
                pass
            _QDRANT_CLIENT = None


atexit.register(close_qdrant_client)


def _build_logs_duckdb() -> dict[str, int]:
    """Materialize high-volume CSV and NDJSON logs into DuckDB with exact 1-based physical line_number."""
    STORAGE_DIR.mkdir(parents=True, exist_ok=True)
    tmp_path = DUCKDB_PATH.with_suffix(".duckdb.tmp")
    if tmp_path.exists():
        tmp_path.unlink()

    counts: dict[str, int] = {}
    con = duckdb.connect(str(tmp_path))
    try:
        # 1. gifting_events.csv (header on line 1, data starts on line 2)
        gifting_path = LOGS_DIR / "gifting_events.csv"
        if gifting_path.exists():
            with gifting_path.open("r", encoding="utf-8", newline="") as f:
                reader = csv.reader(f)
                next(reader, None)  # skip header (line 1)
                rows = [
                    (idx, r[0], r[1], r[2], r[3], r[4], r[5], float(r[6]))
                    for idx, r in enumerate(reader, start=2)
                    if len(r) >= 7
                ]
            df_g = pd.DataFrame(
                rows,
                columns=[
                    "line_number",
                    "timestamp_utc",
                    "viewer_id",
                    "viewer_created_at",
                    "viewer_ip",
                    "creator_id",
                    "item_type",
                    "amount_inr",
                ],
            )
            con.register("_tmp_gifting", df_g)
            con.execute(
                """
                CREATE TABLE gifting_events AS
                SELECT
                    CAST(line_number AS INTEGER) AS line_number,
                    CAST(timestamp_utc AS VARCHAR) AS timestamp_utc,
                    CAST(viewer_id AS VARCHAR) AS viewer_id,
                    CAST(viewer_created_at AS VARCHAR) AS viewer_created_at,
                    CAST(viewer_ip AS VARCHAR) AS viewer_ip,
                    CAST(creator_id AS VARCHAR) AS creator_id,
                    CAST(item_type AS VARCHAR) AS item_type,
                    CAST(amount_inr AS DOUBLE) AS amount_inr
                FROM _tmp_gifting
                """
            )
            con.unregister("_tmp_gifting")
            counts["gifting_events"] = len(rows)

        # 2. payment_gateway.csv (header on line 1, data starts on line 2)
        pg_path = LOGS_DIR / "payment_gateway.csv"
        if pg_path.exists():
            with pg_path.open("r", encoding="utf-8", newline="") as f:
                reader = csv.reader(f)
                next(reader, None)
                rows = [
                    (idx, r[0], r[1], r[2], r[3], float(r[4]), r[5], r[6])
                    for idx, r in enumerate(reader, start=2)
                    if len(r) >= 7
                ]
            df_p = pd.DataFrame(
                rows,
                columns=[
                    "line_number",
                    "timestamp_utc",
                    "txn_id",
                    "gateway_ref",
                    "event_type",
                    "amount_inr",
                    "status",
                    "error_code",
                ],
            )
            con.register("_tmp_pg", df_p)
            con.execute(
                """
                CREATE TABLE payment_gateway AS
                SELECT
                    CAST(line_number AS INTEGER) AS line_number,
                    CAST(timestamp_utc AS VARCHAR) AS timestamp_utc,
                    CAST(txn_id AS VARCHAR) AS txn_id,
                    CAST(gateway_ref AS VARCHAR) AS gateway_ref,
                    CAST(event_type AS VARCHAR) AS event_type,
                    CAST(amount_inr AS DOUBLE) AS amount_inr,
                    CAST(status AS VARCHAR) AS status,
                    CAST(error_code AS VARCHAR) AS error_code
                FROM _tmp_pg
                """
            )
            con.unregister("_tmp_pg")
            counts["payment_gateway"] = len(rows)

        # 3. cloud_acl_audit.json (NDJSON, data starts on line 1)
        acl_path = LOGS_DIR / "cloud_acl_audit.json"
        if acl_path.exists():
            rows = []
            with acl_path.open("r", encoding="utf-8") as f:
                for idx, raw_line in enumerate(f, start=1):
                    line = raw_line.strip()
                    if not line:
                        continue
                    obj = json.loads(line)
                    rows.append(
                        (
                            idx,
                            obj.get("timestamp_utc", ""),
                            obj.get("actor_ip", ""),
                            obj.get("resource", ""),
                            obj.get("action", ""),
                            obj.get("status", ""),
                            obj.get("details", ""),
                        )
                    )
            df_a = pd.DataFrame(
                rows,
                columns=[
                    "line_number",
                    "timestamp_utc",
                    "actor_ip",
                    "resource",
                    "action",
                    "status",
                    "details",
                ],
            )
            con.register("_tmp_acl", df_a)
            con.execute(
                """
                CREATE TABLE cloud_acl_audit AS
                SELECT
                    CAST(line_number AS INTEGER) AS line_number,
                    CAST(timestamp_utc AS VARCHAR) AS timestamp_utc,
                    CAST(actor_ip AS VARCHAR) AS actor_ip,
                    CAST(resource AS VARCHAR) AS resource,
                    CAST(action AS VARCHAR) AS action,
                    CAST(status AS VARCHAR) AS status,
                    CAST(details AS VARCHAR) AS details
                FROM _tmp_acl
                """
            )
            con.unregister("_tmp_acl")
            counts["cloud_acl_audit"] = len(rows)
    finally:
        con.close()

    if DUCKDB_PATH.exists():
        DUCKDB_PATH.unlink()
    tmp_path.replace(DUCKDB_PATH)
    return counts


def build_offline_indices(
    progress_cb: Callable[[str], None] | None = None,
) -> tuple[list[ChunkRecord], dict]:
    """Build BM25, evidence store, and DuckDB log tables locally (zero API calls)."""
    STORAGE_DIR.mkdir(parents=True, exist_ok=True)
    if progress_cb:
        progress_cb("Parsing documents, emails, and Slack threads...")
    chunks = parse_all_sources()

    if progress_cb:
        progress_cb(f"Building BM25 lexical index over {len(chunks)} chunks...")
    tokenized_corpus = [tokenize_for_bm25(c.text) for c in chunks]
    bm25 = BM25Okapi(tokenized_corpus)

    with BM25_PATH.open("wb") as f:
        pickle.dump(
            {"bm25": bm25, "chunk_ids": [c.chunk_id for c in chunks]},
            f,
        )

    chunk_map: dict[str, dict] = {}
    by_citation: dict[str, list[str]] = {}
    threads: dict[str, list[str]] = {}
    for c in chunks:
        c_dict = c.to_dict()
        chunk_map[c.chunk_id] = c_dict
        by_citation.setdefault(c.citation, []).append(c.chunk_id)
        if c.thread_id:
            threads.setdefault(c.thread_id, []).append(c.chunk_id)

    evidence_payload = {
        "chunks": chunk_map,
        "by_citation": by_citation,
        "threads": threads,
    }
    EVIDENCE_STORE_PATH.write_text(
        json.dumps(evidence_payload, ensure_ascii=False), encoding="utf-8"
    )

    if progress_cb:
        progress_cb("Materializing structured logs into DuckDB with exact line numbers...")
    log_counts = _build_logs_duckdb()

    prev_meta = {}
    if INDEX_META_PATH.exists():
        try:
            prev_meta = json.loads(INDEX_META_PATH.read_text(encoding="utf-8"))
        except Exception:
            prev_meta = {}

    vectors_ready = prev_meta.get("vectors_ready", False) if QDRANT_DIR.exists() else False
    vector_count = prev_meta.get("vector_count", 0) if vectors_ready else 0
    if vectors_ready and not vector_count:
        cache_path = STORAGE_DIR / "embed_cache.pkl"
        if cache_path.exists():
            try:
                vector_count = len(pickle.loads(cache_path.read_bytes()).get("vectors", {}))
            except Exception:
                pass

    meta = {
        "offline_built_at": datetime.now(timezone.utc).isoformat(),
        "total_chunks": len(chunks),
        "doc_chunks": sum(1 for c in chunks if c.source_type == "doc"),
        "email_chunks": sum(1 for c in chunks if c.source_type == "email"),
        "slack_chunks": sum(1 for c in chunks if c.source_type == "slack"),
        "duckdb_rows": log_counts,
        "vectors_ready": vectors_ready,
        "embed_model": prev_meta.get("embed_model", ""),
        "vector_dim": prev_meta.get("vector_dim", 0),
        "vector_count": vector_count,
        "vector_scope": prev_meta.get("vector_scope", ""),
        "vectors_built_at": prev_meta.get("vectors_built_at", ""),
    }
    INDEX_META_PATH.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return chunks, meta


def _extract_retry_delay_seconds(err_msg: str, default: float = 25.0) -> float:
    m = re.search(r"retry in (\d+(?:\.\d+)?)s", err_msg, re.IGNORECASE)
    if m:
        return min(max(float(m.group(1)) + 2.0, 5.0), 75.0)
    m2 = re.search(r"retryDelay[\"']?\s*[:=]\s*[\"']?(\d+(?:\.\d+)?)s", err_msg, re.IGNORECASE)
    if m2:
        return min(max(float(m2.group(1)) + 2.0, 5.0), 75.0)
    return default


def _embed_batch_with_retry(
    client: genai.Client,
    texts: list[str],
    model: str,
    max_retries: int = 6,
    progress_cb: Callable[[str], None] | None = None,
) -> list[list[float]]:
    delay = 25.0
    for attempt in range(max_retries):
        try:
            resp = client.models.embed_content(model=model, contents=texts)
            return [list(emb.values) for emb in resp.embeddings]
        except Exception as exc:
            err = str(exc)
            low = err.lower()
            is_retryable = any(
                k in low for k in ("429", "resource_exhausted", "quota", "rate", "503", "500")
            )
            if not is_retryable or attempt == max_retries - 1:
                raise
            wait_s = _extract_retry_delay_seconds(err, default=delay)
            if progress_cb:
                progress_cb(f"Gemini free-tier rate limit (100/min); waiting {wait_s:.0f}s to resume...")
            time.sleep(wait_s)
            delay = min(delay * 1.5, 70.0)
    raise RuntimeError("Embedding batch failed after retries.")


def build_qdrant_vectors(
    gemini_api_key: str = "",
    chunks: list[ChunkRecord] | None = None,
    scope: str = "docs",
    progress_cb: Callable[[str], None] | None = None,
) -> dict:
    """Embed chunks in batches using Gemini (resumable & free-tier 100/min safe) into Local Qdrant."""
    resolved_key = (gemini_api_key or get_gemini_api_key()).strip()
    if not resolved_key:
        raise ValueError("GEMINI_API_KEY is required in backend `.env` to build Qdrant vector embeddings.")

    if chunks is None:
        chunks = parse_all_sources()

    target_chunks = (
        [c for c in chunks if c.source_type == "doc"]
        if scope == "docs"
        else list(chunks)
    )

    cache_path = STORAGE_DIR / "embed_cache.pkl"
    embed_cache: dict[str, list[float]] = {}
    if cache_path.exists():
        try:
            cached_obj = pickle.loads(cache_path.read_bytes())
            if cached_obj.get("model") == GEMINI_EMBED_MODEL:
                embed_cache = dict(cached_obj.get("vectors", {}))
        except Exception:
            embed_cache = {}

    client = genai.Client(api_key=resolved_key)
    missing = [c for c in target_chunks if c.chunk_id not in embed_cache]
    total_missing = len(missing)

    for start in range(0, total_missing, EMBED_BATCH_SIZE):
        batch = missing[start : start + EMBED_BATCH_SIZE]
        if progress_cb:
            progress_cb(
                f"Embedding {scope} chunks {start + 1}-{min(start + len(batch), total_missing)} "
                f"of {total_missing} remaining..."
            )
        vectors = _embed_batch_with_retry(
            client,
            [c.text for c in batch],
            GEMINI_EMBED_MODEL,
            progress_cb=progress_cb,
        )
        for chunk, vec in zip(batch, vectors):
            embed_cache[chunk.chunk_id] = vec
        # Persist progress after every batch so nothing is lost on interruption
        STORAGE_DIR.mkdir(parents=True, exist_ok=True)
        cache_path.write_bytes(
            pickle.dumps({"model": GEMINI_EMBED_MODEL, "vectors": embed_cache})
        )

    embedded_pairs = [
        (c, embed_cache[c.chunk_id]) for c in chunks if c.chunk_id in embed_cache
    ]
    if not embedded_pairs:
        raise RuntimeError("No vectors were generated.")

    vector_dim = len(embedded_pairs[0][1])
    close_qdrant_client()
    if QDRANT_DIR.exists():
        shutil.rmtree(QDRANT_DIR)
    QDRANT_DIR.mkdir(parents=True, exist_ok=True)

    qdrant = QdrantClient(path=str(QDRANT_DIR))
    try:
        qdrant.create_collection(
            collection_name=QDRANT_COLLECTION,
            vectors_config=VectorParams(size=vector_dim, distance=Distance.COSINE),
        )
        points = [
            PointStruct(
                id=idx,
                vector=vec,
                payload={
                    "chunk_id": chunk.chunk_id,
                    "citation": chunk.citation,
                    "source_type": chunk.source_type,
                    "filename": chunk.filename,
                    "locator": chunk.locator,
                    "title": chunk.title,
                    "thread_id": chunk.thread_id,
                    "timestamp_utc": chunk.timestamp_utc,
                },
            )
            for idx, (chunk, vec) in enumerate(embedded_pairs)
        ]
        for i in range(0, len(points), 200):
            qdrant.upsert(collection_name=QDRANT_COLLECTION, points=points[i : i + 200])
    finally:
        qdrant.close()

    meta = get_index_status()
    meta.update(
        {
            "vectors_ready": True,
            "vectors_built_at": datetime.now(timezone.utc).isoformat(),
            "embed_model": GEMINI_EMBED_MODEL,
            "vector_dim": vector_dim,
            "vector_count": len(points),
            "vector_scope": scope,
        }
    )
    INDEX_META_PATH.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return meta


def ensure_offline_indices(progress_cb: Callable[[str], None] | None = None) -> dict:
    """Ensure BM25, evidence store, and DuckDB log tables exist."""
    if BM25_PATH.exists() and EVIDENCE_STORE_PATH.exists() and DUCKDB_PATH.exists() and INDEX_META_PATH.exists():
        return get_index_status()
    _, meta = build_offline_indices(progress_cb=progress_cb)
    return meta


def get_index_status() -> dict:
    if INDEX_META_PATH.exists():
        try:
            meta = json.loads(INDEX_META_PATH.read_text(encoding="utf-8"))
            meta["offline_ready"] = BM25_PATH.exists() and EVIDENCE_STORE_PATH.exists() and DUCKDB_PATH.exists()
            meta["vectors_ready"] = bool(meta.get("vectors_ready")) and QDRANT_DIR.exists()
            return meta
        except Exception:
            pass
    return {
        "offline_ready": False,
        "vectors_ready": False,
        "total_chunks": 0,
    }
