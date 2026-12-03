"""MWI Forensic Copilot — Streamlit Application."""

from __future__ import annotations

import streamlit as st

from src.agent.orchestrator import run_investigation
from src.config import DEFAULT_GEMINI_MODEL, GEMINI_MODELS, get_gemini_api_key
from src.ingestion.indexer import (
    build_offline_indices,
    build_qdrant_vectors,
    ensure_offline_indices,
    get_index_status,
)
from src.ui.components import (
    DEMO_QUESTIONS,
    inject_custom_css,
    render_investigation_tabs,
    render_verification_bar,
)

st.set_page_config(
    page_title="MWI Forensic Copilot | RAG-Quest 2026",
    page_icon="🔍",
    layout="wide",
    initial_sidebar_state="expanded",
)

inject_custom_css()


@st.cache_resource
def init_offline_storage() -> dict:
    """Ensure BM25, Evidence Store, and DuckDB logs are built once per app process."""
    return ensure_offline_indices()


def _init_session_state() -> None:
    if "messages" not in st.session_state:
        st.session_state.messages = []
    if "pending_question" not in st.session_state:
        st.session_state.pending_question = ""


_init_session_state()
init_offline_storage()
index_status = get_index_status()
backend_key_ready = bool(get_gemini_api_key())

with st.sidebar:
    st.title("MWI Forensic Copilot")
    st.caption("Cross-Source Agentic RAG · Docs, SQLite, Logs, Emails & Slack")

    st.subheader("1. Model Configuration")
    gemini_model = st.selectbox(
        "Gemini Model",
        options=GEMINI_MODELS,
        index=GEMINI_MODELS.index(DEFAULT_GEMINI_MODEL) if DEFAULT_GEMINI_MODEL in GEMINI_MODELS else 0,
        help="Auto-switches to gemini-3.5-flash-lite if your primary model hits a free-tier rate limit.",
    )
    if not backend_key_ready:
        st.warning("`GEMINI_API_KEY` is not set in backend `.env` or server secrets.")

    st.divider()
    st.subheader("2. Index Status")
    offline_ok = index_status.get("offline_ready", False)
    vec_ok = index_status.get("vectors_ready", False)
    st.markdown(
        f"- **BM25 + DuckDB + SQLite:** {'Ready' if offline_ok else 'Not Built'} "
        f"({index_status.get('total_chunks', 0)} chunks)\n"
        f"- **Qdrant Vectors (Gemini):** "
        f"{'Ready (' + str(index_status.get('vector_count', 0)) + ' vectors)' if vec_ok else 'BM25 Fallback Active'}"
    )

    vector_scope = st.radio(
        "Vector Scope (Free Tier: 100 chunks/min)",
        options=["docs", "all"],
        index=0,
        horizontal=True,
        format_func=lambda s: "Core Docs (157, ~1 min)" if s == "docs" else "All (1,007, ~10 min)",
    )

    b1, b2 = st.columns(2)
    if b1.button("Build Vectors", use_container_width=True, disabled=not backend_key_ready):
        with st.status("Building resumable Gemini embeddings -> Local Qdrant...", expanded=True) as status:
            chunks, _ = build_offline_indices(progress_cb=lambda msg: st.write(msg))
            meta = build_qdrant_vectors(
                chunks=chunks,
                scope=vector_scope,
                progress_cb=lambda msg: st.write(msg),
            )
            status.update(
                label=f"Indexed {meta.get('vector_count', 0)} vectors in Local Qdrant!",
                state="complete",
            )
        st.rerun()

    if b2.button("Rebuild Offline", use_container_width=True):
        with st.spinner("Rebuilding BM25 + DuckDB log tables..."):
            build_offline_indices()
        st.success("Offline indices rebuilt!")
        st.rerun()

    if not vec_ok:
        st.caption(
            "Tip: Click **Build Vectors** once (~1 min) to enable Hybrid Qdrant + BM25 search. "
            "Offline BM25 works right away."
        )

    st.divider()
    st.subheader("3. Demo Investigations")
    for idx, demo in enumerate(DEMO_QUESTIONS):
        if st.button(demo["label"], key=f"demo_btn_{idx}", use_container_width=True):
            st.session_state.pending_question = demo["question"]

    if st.button("Clear Chat History", use_container_width=True):
        st.session_state.messages = []
        st.rerun()

st.title("Enterprise Forensic Investigation Copilot")
st.caption(
    "Ask multi-hop questions across MWI policies (PDF/DOCX/MD), `mwi_enterprise.db` (SQLite), "
    "38,000+ log/CSV lines (DuckDB + line scanner), emails, and Slack threads."
)

for idx, msg in enumerate(st.session_state.messages):
    with st.chat_message(msg["role"]):
        st.markdown(msg["content"])
        if msg["role"] == "assistant" and msg.get("result"):
            render_verification_bar(msg["result"])
            render_investigation_tabs(msg["result"], key_prefix=f"hist_{idx}")

prompt_input = st.chat_input("Ask an investigative question across MWI's knowledge base...")
active_question = st.session_state.pending_question or prompt_input
if st.session_state.pending_question:
    st.session_state.pending_question = ""

if active_question:
    st.session_state.messages.append({"role": "user", "content": active_question})
    with st.chat_message("user"):
        st.markdown(active_question)

    with st.chat_message("assistant"):
        with st.status("Investigating across MWI sources...", expanded=True) as status:
            try:
                result = run_investigation(
                    question=active_question,
                    gemini_model=gemini_model,
                    on_step=lambda m: st.write(m),
                )
                status.update(
                    label=f"Investigation complete ({len(result['trace'])} tool hops via {result['model_used']})",
                    state="complete",
                    expanded=False,
                )
            except Exception as exc:
                status.update(label="Investigation failed", state="error")
                st.error(str(exc))
                result = None

        if result:
            st.markdown(result["answer"])
            render_verification_bar(result)
            render_investigation_tabs(result, key_prefix=f"cur_{len(st.session_state.messages)}")
            st.session_state.messages.append(
                {
                    "role": "assistant",
                    "content": result["answer"],
                    "result": result,
                }
            )
