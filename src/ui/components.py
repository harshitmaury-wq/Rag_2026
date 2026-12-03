"""Reusable Streamlit UI components for trace, evidence inspection, and timeline views."""

from __future__ import annotations

from typing import Any

import streamlit as st

DEMO_QUESTIONS: list[dict[str, str]] = [
    {
        "label": "Quiz #1: Unqualified Q3 Payout",
        "question": (
            "Which creator received a major Q3 payout despite failing mandatory onboarding "
            "requirements? How much was paid, and who approved it?"
        ),
    },
    {
        "label": "Quiz #2: S3 PII & SDK Exposure",
        "question": (
            "Which cloud storage bucket caused the PII and SDK exposure? What files were inside "
            "it, and which security standard did it violate?"
        ),
    },
    {
        "label": "Fraud Ring & Gift Laundering",
        "question": (
            "Investigate suspicious Super-Crown gifting and fraud overrides across gifting_events.csv, "
            "fraud_overrides, and the HDFC fraud alert email. Which creators and viewers are involved?"
        ),
    },
    {
        "label": "DMCA Strike & Takedown SLA",
        "question": (
            "Check the Apex Audio Vortex DMCA notice and compare the dmca_strikes database records "
            "against MWI's Copyright and DMCA Compliance SOP."
        ),
    },
    {
        "label": "CDN / Chat Incident Postmortem",
        "question": (
            "What caused Incident 2026-008 or 2026-012, how long did detection-to-notification take "
            "in the incidents table, and did it meet MWI's breach notification policy?"
        ),
    },
    {
        "label": "Payment Gateway Failures",
        "question": (
            "Find failed or anomalous payment gateway events in payment_gateway.csv and cross-check "
            "them against the transactions table."
        ),
    },
]

SOURCE_BADGE_COLORS = {
    "doc": "#2563eb",
    "sql": "#059669",
    "log": "#d97706",
    "email": "#7c3aed",
    "slack": "#db2777",
}


def inject_custom_css() -> None:
    st.markdown(
        """
        <style>
        .main .block-container { padding-top: 1.5rem; padding-bottom: 2rem; max-width: 1200px; }
        .mwi-badge {
            display: inline-block;
            padding: 2px 9px;
            border-radius: 999px;
            font-size: 0.76rem;
            font-weight: 600;
            color: white;
            margin-right: 6px;
            margin-bottom: 4px;
        }
        .mwi-card {
            border: 1px solid rgba(148, 163, 184, 0.25);
            border-radius: 10px;
            padding: 0.85rem 1rem;
            margin-bottom: 0.65rem;
            background: rgba(15, 23, 42, 0.03);
        }
        .mwi-metric-row {
            display: flex;
            gap: 0.75rem;
            flex-wrap: wrap;
            margin: 0.5rem 0 0.75rem 0;
        }
        </style>
        """,
        unsafe_allow_html=True,
    )


def render_verification_bar(result: dict[str, Any]) -> None:
    ver = result.get("verification", {})
    col1, col2, col3 = st.columns(3)
    col1.metric("Model", f"{result.get('model_used', 'N/A')}")
    col2.metric("Tool Hops", f"{len(result.get('trace', []))}")
    col3.metric(
        "Verified Citations",
        f"{ver.get('verified_count', 0)}/{ver.get('total_cited', 0)} ({ver.get('grounding_pct', 100.0)}%)",
    )
    if result.get("fallback_reason"):
        st.warning(result["fallback_reason"])
    if ver.get("unverified_citations"):
        st.warning(
            "Unverified citation strings detected: " + ", ".join(ver["unverified_citations"])
        )


def render_investigation_tabs(result: dict[str, Any], key_prefix: str) -> None:
    tab_trace, tab_evidence, tab_timeline = st.tabs(
        [
            f"Agent Trace ({len(result.get('trace', []))})",
            f"Evidence Inspector ({len(result.get('evidence', []))})",
            f"UTC Timeline ({len(result.get('timeline', []))})",
        ]
    )

    with tab_trace:
        trace = result.get("trace", [])
        if not trace:
            st.info("No external tool calls were needed.")
        for idx, step in enumerate(trace, start=1):
            err_tag = " [Self-corrected retry]" if step.get("error") else ""
            header = (
                f"Hop #{step['step']} · `{step['tool']}` · {step['duration_ms']} ms · "
                f"{step['citations_found']} citations{err_tag}"
            )
            with st.expander(header, expanded=(idx == 1)):
                st.json(step.get("args", {}))
                if step.get("error"):
                    st.error(step["error"])
                else:
                    st.code(step.get("preview", ""), language="json")

    with tab_evidence:
        evidence = result.get("evidence", [])
        if not evidence:
            st.info("No raw evidence records collected.")
        else:
            types_present = sorted({e.get("source_type", "other") for e in evidence})
            c1, c2 = st.columns([1, 2])
            chosen_type = c1.selectbox(
                "Filter source",
                options=["all"] + types_present,
                key=f"{key_prefix}_ev_filter",
            )
            search_txt = c2.text_input(
                "Filter evidence text / citation",
                value="",
                key=f"{key_prefix}_ev_search",
            ).strip().lower()

            filtered = [
                e
                for e in evidence
                if (chosen_type == "all" or e.get("source_type") == chosen_type)
                and (
                    not search_txt
                    or search_txt in e.get("citation", "").lower()
                    or search_txt in e.get("excerpt", "").lower()
                    or search_txt in e.get("title", "").lower()
                )
            ]
            st.caption(f"Showing {len(filtered)} of {len(evidence)} evidence items")
            for ev in filtered[:60]:
                stype = ev.get("source_type", "doc")
                color = SOURCE_BADGE_COLORS.get(stype, "#475569")
                ts_label = f" · `{ev['timestamp_utc']}`" if ev.get("timestamp_utc") else ""
                st.markdown(
                    f'<span class="mwi-badge" style="background:{color};">{stype.upper()}</span> '
                    f"**`{ev['citation']}`**{ts_label}",
                    unsafe_allow_html=True,
                )
                with st.expander(ev.get("title", ev["citation"]), expanded=False):
                    st.text(ev.get("excerpt", ""))

    with tab_timeline:
        timeline = result.get("timeline", [])
        if not timeline:
            st.info("No timestamped UTC events were extracted for this query.")
        else:
            for item in timeline:
                stype = item.get("source_type", "log")
                color = SOURCE_BADGE_COLORS.get(stype, "#475569")
                st.markdown(
                    f"**`{item['timestamp_utc']}`** "
                    f'<span class="mwi-badge" style="background:{color};">{stype.upper()}</span> '
                    f"`{item['citation']}` — {item['title']}",
                    unsafe_allow_html=True,
                )
                st.caption(item.get("excerpt", ""))
