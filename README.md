# MWI Forensic Copilot — Cross-Source Agentic RAG

An enterprise multi-hop investigative RAG assistant built for **Media Wave Interactive Pvt. Ltd. ("MWI")** (`mwi_dataset`).  
Instead of forcing relational databases, raw server logs, and unstructured policies into a single vector store, **MWI Forensic Copilot** equips a Gemini tool-calling agent with five specialized retrieval engines, full thread expansion, and a post-generation citation verifier inside a transparent Glass-Box Streamlit UI.

---

## Screenshots

### Cloud Security & ACL Audit Investigation (Audit Logs + Security Policy PDF)
![Cloud Bucket Exposure Investigation](docs/screenshots/q1-bucket-exposure.png)

### Multi-Source Financial & Policy Investigation (Policy PDF + SQLite + Entity Resolution)
![Q3 Payout Exception Investigation](docs/screenshots/q2-payout-investigation.png)

---

## Architecture Overview

```mermaid
flowchart TD
    UI["Streamlit Glass-Box UI (app.py)"] --> Agent["Gemini Agentic Orchestrator (Up to 10 Hops)"]
    Agent --> T1["Hybrid Docs & Comms (Local Qdrant + BM25 RRF + Threads)"]
    Agent --> T2["Read-Only SQLite Engine (11 Tables + Auto PK Tags)"]
    Agent --> T3["DuckDB Log Analytics (28,000 CSV/JSON Rows + line_number)"]
    Agent --> T4["Line-Indexed Log Scanner (Regex + UTC Window)"]
    Agent --> T5["Cross-Source Entity Resolver (IDs, IPs, Handles, Buckets)"]

    T1 --> V["Citation Verifier & Evidence Store"]
    T2 --> V
    T3 --> V
    T4 --> V
    T5 --> V

    V --> Out["Verified Answer + Agent Trace + Evidence Inspector + UTC Timeline"]
```

---

## Why Multi-Tool Agentic RAG?

Standard single-store vector RAG breaks down on heterogeneous enterprise investigations:
* **Relational Joins & Aggregations:** Vector similarity cannot execute multi-table SQL `JOIN`s, filter `kyc_status != 'VERIFIED'`, or rank payouts accurately.
* **High-Volume Logs:** Embedding 48,000+ raw log and CSV lines introduces heavy retrieval noise and loses exact line numbers.
* **Conversational Context:** Chunking individual emails or Slack messages in isolation breaks multi-reply threads.

**MWI Forensic Copilot** routes each investigative sub-step to the right engine:

| Data Modality | Source Files | Retrieval Engine | Citation Format |
| :--- | :--- | :--- | :--- |
| **Policies, SOPs, Specs, Postmortems** | 31 docs (`.pdf`, `.docx`, `.md`, `.txt`) + 2 attachments | **Local Embedded Qdrant + BM25 (RRF)** | `[DOC: <filename>#p<page>]` / `#s<section>` |
| **Corporate Emails** | `emails/emails.json` (200 emails) | **BM25 + Thread Graph Expansion** | `[EMAIL: <email_id>]` |
| **Internal Slack** | `slack/messages.json` (650 messages) | **BM25 + User/Channel Enrichment + Threads** | `[SLACK: <message_id>]` |
| **Relational Database** | `database/mwi_enterprise.db` (11 tables) | **Read-Only SQLite (`mode=ro`)** | `[SQL: <table>:<primary_key>]` |
| **Structured CSV / NDJSON Logs** | `gifting_events.csv`, `payment_gateway.csv`, `cloud_acl_audit.json` (28,000 rows) | **DuckDB (`read_only=True`, exact `line_number`)** | `[LOG: <filename>:<line_number>]` |
| **Raw System Logs** | `auth_access.log`, `moderation_audit.log`, `rtmp_ingest.log` (20,000 lines) | **Line-Indexed Scanner (Terms / Regex / UTC)** | `[LOG: <filename>:<line_number>]` |

---

## Key Capabilities

### 1. Multi-Hop Agentic Orchestration (`src/agent/orchestrator.py`)
* Runs an iterative Gemini tool-calling loop (`gemini-2.5-flash` default, selectable `gemini-3.5-flash-lite` / `gemini-3.8-flash`) with up to `MAX_AGENT_STEPS = 10` hops.
* Automatically parses API rate-limit cooldowns (`retryDelay`) and switches to `gemini-3.5-flash-lite` if the primary model hits quota limits.
* Supports **self-healing SQL**: when a query references a mistyped column, `sqlite_tool.py` returns the exact table schema so the agent corrects itself on the next hop.

### 2. Hybrid Retrieval & Exact Line Preservation (`src/ingestion/`, `src/tools/`)
* **Local Qdrant + BM25 RRF:** Combines `3072`-dimensional Gemini embeddings stored in embedded local Qdrant (`storage/qdrant`) with a custom ID-preserving BM25 index (`storage/bm25_index.pkl`), falling back seamlessly to BM25 when vectors are not yet built.
* **Exact DuckDB Line Numbers:** Materializes CSV (data starting at physical line `2`) and NDJSON (starting at line `1`) into `storage/logs.duckdb` with an explicit `line_number` column so aggregations and row filters always emit exact `[LOG: file:line]` citations.
* **Cross-Source Entity Resolution:** `resolve_entity` cross-references any `EMP-xxx`, `CR-xxx`, `AG-xx`, `TXN-xxx`, `PAY-xxx`, IP address, or S3 bucket across SQLite, emails, Slack, and logs in one call.

### 3. Security & Citation Verification (`src/agent/verifier.py`)
* **Backend-Only Credentials:** `GEMINI_API_KEY` is loaded strictly on the backend (`src/config.py`) from `.env`, environment variables, or deployment secrets—never exposed in the UI.
* **Read-Only Database Enforcement:** SQLite opens in `mode=ro` URI mode and DuckDB in `read_only=True`, with strict regex blocking of all write/DDL statements (`INSERT`, `UPDATE`, `DELETE`, `DROP`, `ALTER`, `PRAGMA`).
* **Post-Generation Citation Verifier:** Parses all `[DOC: ...]`, `[SQL: ...]`, `[LOG: ...]`, `[EMAIL: ...]`, and `[SLACK: ...]` tags (including comma-grouped citations) against actual retrieved tool outputs and reports a live grounding score.

### 4. Glass-Box Forensic UI (`app.py`, `src/ui/components.py`)
* **Agent Trace Tab:** Displays every tool hop, query/SQL arguments, latency (ms), and preview output.
* **Evidence Inspector Tab:** Filterable raw source viewer showing exact SQL rows, log lines, PDF pages, emails, and Slack threads.
* **UTC Timeline Tab:** Chronologically sorted timeline extracted from all timestamped evidence records.
* **Pre-Loaded Demo Investigations:** Six one-click investigative scenarios in the sidebar alongside open-ended chat.

---

## Project Structure

```text
Rag_2026/
├── app.py                        # Streamlit UI entry point
├── requirements.txt              # Python dependencies
├── Dockerfile                    # Container deployment configuration
├── .env.example                  # Environment variable template
├── .gitignore                    # Excludes .env, storage/, and caches
├── .streamlit/
│   └── config.toml               # Headless & telemetry configuration
├── docs/
│   └── screenshots/              # UI screenshots for documentation
├── mwi_dataset/                  # Enterprise dataset (44 files across 5 modalities)
│   ├── database/                 # mwi_enterprise.db (11 SQLite tables)
│   ├── documents/                # 31 PDF, DOCX, MD, and TXT files
│   ├── emails/                   # emails.json + attachments/
│   ├── logs/                     # .log, .csv, and .json audit/ingest files
│   └── slack/                    # channels.json, users.json, messages.json
├── src/
│   ├── config.py                 # Paths, model lists, PK map, backend key loader
│   ├── ingestion/
│   │   ├── parsers.py            # PDF, DOCX, MD/TXT, Email, and Slack parsers
│   │   └── indexer.py            # BM25, DuckDB, Evidence Store & Qdrant builder
│   ├── tools/
│   │   ├── doc_comms_tool.py     # Hybrid Qdrant + BM25 RRF + thread expansion
│   │   ├── sqlite_tool.py        # Read-only SQLite query engine + PK tagger
│   │   ├── log_csv_tool.py       # DuckDB SQL + line-indexed raw log scanner
│   │   └── entity_tool.py        # Cross-source entity dossier lookup
│   ├── agent/
│   │   ├── prompts.py            # Schema-aware multi-hop system instructions
│   │   ├── orchestrator.py       # Gemini tool-calling loop, trace & timeline
│   │   └── verifier.py           # Post-generation citation verification
│   └── ui/
│       └── components.py         # Demo presets, metrics bar, trace & evidence tabs
└── tests/
    └── test_tools.py             # Offline pytest suite covering parsers & tools
```

---

## Setup & Running Locally

### 1. Configure Environment Variables
Copy `.env.example` to `.env` in the repository root and paste your Gemini API key:

```bash
cp .env.example .env
```

Edit `.env`:
```env
GEMINI_API_KEY=paste_your_api_key_here
GEMINI_MODEL=gemini-2.5-flash
GEMINI_EMBED_MODEL=gemini-embedding-001
```

### 2. Install Dependencies & Launch
```bash
pip install -r requirements.txt
streamlit run app.py
```

### 3. Build Vector Index (Optional First-Run Step)
* Offline indexes (**BM25 + DuckDB + Evidence Store**) build automatically on startup.
* In the sidebar under **2. Index Status**, select **Core Docs** or **All** and click **Build Vectors** once to generate embedded Qdrant vectors in `storage/qdrant`.

---

## Testing

Run the automated test suite (verifies parsers, read-only SQLite, DuckDB exact line numbers, mixed log formats, BM25 + thread expansion, entity resolution, and citation verification):

```bash
pytest -v
```


<<<<<<< HEAD

=======
>>>>>>> 85568d2b8cb8388e535ec07652e5ccad3cd24fa0
