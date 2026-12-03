# MWI Forensic Copilot — Cross-Source Agentic RAG

Built for the **RAG-Quest 2026** enterprise investigation dataset (`mwi_dataset` — Media Wave Interactive Pvt. Ltd.).

## Why Multi-Tool Agentic RAG?
Naive vector-only RAG struggles with relational joins, numeric aggregations, and 38,000+ lines of raw logs. **MWI Forensic Copilot** routes every question across 4 specialized retrieval engines powered by **Gemini Free Tier** and cites exact sources:

| Modality | Engine | Citation Format |
| :--- | :--- | :--- |
| Policies, SOPs, Postmortems, DOCX, MD | **Local Qdrant + BM25 (RRF)** | `[DOC: <file>#p<page>]` |
| Corporate Emails & Attachments | **Local Qdrant + BM25 + Thread Graph** | `[EMAIL: EM-xxxx]` |
| Slack Channels & Threads | **Local Qdrant + BM25 + Thread Graph** | `[SLACK: SL-xxxx]` |
| Enterprise Database (`mwi_enterprise.db`) | **Read-Only SQLite Engine** | `[SQL: <table>:<pk>]` |
| Logs & CSVs (`logs/`) | **DuckDB (`line_number` preserved) + Line Scanner** | `[LOG: <file>:<line>]` |

## Free-Tier Setup (₹0 / No Credit Card)
1. Get a free **Gemini API key** at [Google AI Studio](https://aistudio.google.com/apikey).
2. Copy `.env.example` to `.env` and set your `GEMINI_API_KEY` on the backend:
   ```bash
   cp .env.example .env
   ```
3. Install dependencies and launch:
   ```bash
   pip install -r requirements.txt
   streamlit run app.py
   ```
4. Click **Build Vectors** once in the sidebar (~1 min for Core Docs) to populate embedded Local Qdrant (`storage/qdrant`). Offline BM25 + SQLite + DuckDB also works out of the box.

## Run Automated Tests
```bash
pytest -v
```

## Deploy for Free
- **Streamlit Community Cloud:** Push this repo to GitHub and deploy `app.py` (set `GEMINI_API_KEY` in Secrets).
- **Render / Railway / Hugging Face Spaces:** Use the included `Dockerfile`.
