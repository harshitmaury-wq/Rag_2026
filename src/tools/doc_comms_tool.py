"""Hybrid Qdrant + BM25 RRF search over documents, emails, and Slack with thread expansion."""

from __future__ import annotations

import json
import pickle
from typing import Any

from google import genai
from qdrant_client.models import FieldCondition, Filter, MatchValue

from src.config import BM25_PATH, EVIDENCE_STORE_PATH, GEMINI_EMBED_MODEL, QDRANT_COLLECTION
from src.ingestion.indexer import ensure_offline_indices, get_qdrant_client, tokenize_for_bm25

_CACHE: dict[str, Any] = {
    "bm25_mtime": 0.0,
    "bm25": None,
    "chunk_ids": [],
    "evidence_mtime": 0.0,
    "evidence": {},
}


def _load_indices() -> tuple[Any, list[str], dict[str, Any]]:
    ensure_offline_indices()
    bm25_mtime = BM25_PATH.stat().st_mtime
    if _CACHE["bm25"] is None or _CACHE["bm25_mtime"] != bm25_mtime:
        with BM25_PATH.open("rb") as f:
            payload = pickle.load(f)
        _CACHE["bm25"] = payload["bm25"]
        _CACHE["chunk_ids"] = payload["chunk_ids"]
        _CACHE["bm25_mtime"] = bm25_mtime

    ev_mtime = EVIDENCE_STORE_PATH.stat().st_mtime
    if not _CACHE["evidence"] or _CACHE["evidence_mtime"] != ev_mtime:
        _CACHE["evidence"] = json.loads(EVIDENCE_STORE_PATH.read_text(encoding="utf-8"))
        _CACHE["evidence_mtime"] = ev_mtime

    return _CACHE["bm25"], _CACHE["chunk_ids"], _CACHE["evidence"]


def get_evidence_record(citation: str) -> list[dict[str, Any]]:
    """Lookup stored chunk records matching a citation like [DOC: file#p2] or [EMAIL: EM-0001]."""
    _, _, evidence = _load_indices()
    chunk_ids = evidence.get("by_citation", {}).get(citation, [])
    chunks = evidence.get("chunks", {})
    return [chunks[cid] for cid in chunk_ids if cid in chunks]


def search_docs_and_comms(
    query: str,
    source_type: str = "all",
    top_k: int = 8,
    expand_threads: bool = True,
    gemini_api_key: str = "",
) -> dict[str, Any]:
    """Hybrid search (Local Qdrant vectors + BM25 RRF, with automatic BM25 fallback)."""
    bm25, chunk_ids, evidence = _load_indices()
    chunks_map: dict[str, dict[str, Any]] = evidence.get("chunks", {})
    threads_map: dict[str, list[str]] = evidence.get("threads", {})

    src_filter = (source_type or "all").strip().lower()
    if src_filter not in {"all", "doc", "email", "slack"}:
        src_filter = "all"
    top_k = max(1, min(int(top_k or 8), 15))

    # 1. BM25 ranking
    query_tokens = tokenize_for_bm25(query)
    bm25_scores = bm25.get_scores(query_tokens) if query_tokens else [0.0] * len(chunk_ids)

    bm25_ranked: list[tuple[str, float]] = []
    for cid, score in zip(chunk_ids, bm25_scores):
        if score <= 0:
            continue
        if src_filter != "all" and chunks_map.get(cid, {}).get("source_type") != src_filter:
            continue
        bm25_ranked.append((cid, float(score)))
    bm25_ranked.sort(key=lambda x: x[1], reverse=True)
    bm25_ranked = bm25_ranked[:30]

    # 2. Vector ranking via Local Qdrant (only if vectors built and Gemini key available)
    vector_ranked: list[tuple[str, float]] = []
    search_mode = "bm25_only"
    if gemini_api_key.strip():
        try:
            qdrant = get_qdrant_client()
            if qdrant is not None:
                gclient = genai.Client(api_key=gemini_api_key.strip())
                emb_resp = gclient.models.embed_content(
                    model=GEMINI_EMBED_MODEL,
                    contents=[query],
                )
                q_vec = list(emb_resp.embeddings[0].values)
                q_filter = None
                if src_filter != "all":
                    q_filter = Filter(
                        must=[FieldCondition(key="source_type", match=MatchValue(value=src_filter))]
                    )
                res = qdrant.query_points(
                    collection_name=QDRANT_COLLECTION,
                    query=q_vec,
                    query_filter=q_filter,
                    limit=30,
                )
                for pt in res.points:
                    cid = (pt.payload or {}).get("chunk_id")
                    if cid:
                        vector_ranked.append((cid, float(pt.score)))
                if vector_ranked:
                    search_mode = "hybrid_qdrant_bm25"
        except Exception:
            search_mode = "bm25_fallback"

    # 3. Reciprocal Rank Fusion (RRF)
    rrf_scores: dict[str, float] = {}
    for rank, (cid, _) in enumerate(bm25_ranked, start=1):
        rrf_scores[cid] = rrf_scores.get(cid, 0.0) + 1.0 / (60.0 + rank)
    for rank, (cid, _) in enumerate(vector_ranked, start=1):
        rrf_scores[cid] = rrf_scores.get(cid, 0.0) + 1.2 / (60.0 + rank)

    sorted_cids = sorted(rrf_scores.keys(), key=lambda c: rrf_scores[c], reverse=True)[:top_k]

    results: list[dict[str, Any]] = []
    citations: list[str] = []
    seen_cites: set[str] = set()
    evidence_items: list[dict[str, Any]] = []
    seen_threads: set[str] = set()

    for cid in sorted_cids:
        rec = chunks_map.get(cid)
        if not rec:
            continue
        cite = rec["citation"]
        excerpt = rec["raw_excerpt"]
        if len(excerpt) > 1600:
            excerpt = excerpt[:1600] + "\n...[truncated]"
        item = {
            "citation": cite,
            "source_type": rec["source_type"],
            "title": rec["title"],
            "timestamp_utc": rec.get("timestamp_utc", ""),
            "thread_id": rec.get("thread_id", ""),
            "score": round(rrf_scores[cid], 5),
            "excerpt": excerpt,
        }
        results.append(item)
        if cite not in seen_cites:
            seen_cites.add(cite)
            citations.append(cite)
            evidence_items.append(
                {
                    "citation": cite,
                    "source_type": rec["source_type"],
                    "title": rec["title"],
                    "timestamp_utc": rec.get("timestamp_utc", ""),
                    "excerpt": rec["raw_excerpt"],
                }
            )

        # Thread expansion for Email & Slack
        tid = rec.get("thread_id", "")
        if expand_threads and tid and tid not in seen_threads:
            seen_threads.add(tid)
            sibling_ids = threads_map.get(tid, [])
            if 1 < len(sibling_ids) <= 12:
                thread_msgs = []
                for sib_id in sibling_ids:
                    if sib_id == cid:
                        continue
                    sib = chunks_map.get(sib_id)
                    if not sib:
                        continue
                    scite = sib["citation"]
                    thread_msgs.append(
                        {
                            "citation": scite,
                            "timestamp_utc": sib.get("timestamp_utc", ""),
                            "excerpt": sib["raw_excerpt"][:700],
                        }
                    )
                    if scite not in seen_cites:
                        seen_cites.add(scite)
                        citations.append(scite)
                        evidence_items.append(
                            {
                                "citation": scite,
                                "source_type": sib["source_type"],
                                "title": sib["title"],
                                "timestamp_utc": sib.get("timestamp_utc", ""),
                                "excerpt": sib["raw_excerpt"],
                            }
                        )
                if thread_msgs:
                    item["thread_context"] = thread_msgs

    return {
        "search_mode": search_mode,
        "hit_count": len(results),
        "results": results,
        "citations": citations,
        "evidence_items": evidence_items,
    }
