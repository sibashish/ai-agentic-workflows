# Gemini Agentic Workflows & Multi-Table `pgvector` RAG Engine

A production-oriented Python toolkit demonstrating **multi-table Guardrailed Retrieval-Augmented Generation (RAG)**, **PostgreSQL 17 (`pgvector`) hybrid vector + keyword retrieval**, **multi-step prompt chaining**, **automatic model fallback**, **Pydantic structured JSON outputs**, and **file-based telemetry logging** using the official `google-genai` SDK.

## Architecture Overview

Every LLM and embedding call passes through a resilient wrapper (`gemini_helper.py`) that enforces a strict 15-second timeout, automatically fails over across model tiers on errors or timeouts, validates structured JSON schemas via Pydantic, and routes token/latency metrics to `gemini_telemetry.log` to keep CLI execution clean.

```mermaid
flowchart TD
    A[User Input / Incident Symptom] --> B{Workflow Mode}

    B -->|2-Step Prompt Chaining| C[Step 1: Structured Analysis]
    B -->|Multi-Table Guardrailed RAG| D[vector_database_helper_gemini.py\n4-Mode Retrieval Engine]

    subgraph PostgreSQL 17 + pgvector
        D --> E[(dba_runbooks\nHistorical Jira Fixes + VECTOR 768)]
        D --> F[(dba_architecture_standards\nDomain Playbooks & Confluence URLs)]
        E --- G[HNSW Cosine + GIN Full-Text Indexes]
        F --- G
    end

    C --> H{gemini_helper.py}
    D --> H
    H -->|Timeout / 503 / 504| I[Fallback Model Chain]
    H -->|200 OK| J[Validated Pydantic JSON / Embeddings]
    I --> J
    H -.->|Async File Telemetry| K[(gemini_telemetry.log)]
    J --> L{3-Tier Pydantic Gate\nScope + Standard + Jira Filter}
    L -->|Off-Topic Query| N[Reject Out-of-Domain Request]
    L -->|Valid DB Issue| O[Context Augmentation & Synthesis]
    O --> H
    H --> M[Cited Confluence URLs, Jira IDs & Remediation Plan]
```

## Key Features
* **Multi-Table Guardrailed RAG (`vectordb_rag_troubleshooting.py`):** Queries two separate `pgvector` collections in parallel—`dba_runbooks` (specific past Jira incidents) and `dba_architecture_standards` (broad domain playbooks with Confluence URLs)—and passes candidates through a **Three-Tier Pydantic Gate (`RelevanceCheck`)**:
  1. **Out-of-Domain Scope Guardrail (`is_valid_db_issue`):** Immediately detects and rejects non-technical or unrelated prompts (preventing forced context injection and hallucinated runbooks).
  2. **Domain Standard Verification (`relevant_standard_id`):** Attaches internal Confluence playbooks (`STD-CONN-01`, `STD-PERF-02`, etc.) only when they genuinely apply to the user's symptom.
  3. **Jira False-Positive Filter (`relevant_jira_ids`):** Surfaces exact Jira IDs (`DBRE-104`, etc.) only when a historical ticket solves the specific database engine and error symptom.
* **Zero-ETL Hybrid Search in PostgreSQL (`vector_database_helper_gemini.py`):** Combines dense semantic cosine similarity (`<=>`) via **HNSW** indexes with sparse full-text keyword ranking (`ts_rank_cd`) via **GIN** indexes inside a single ACID-compliant PostgreSQL 17 instance.
* **4-Mode Unified Retrieval Engine:** Supports `"dense"`, `"sparse"`, `"hybrid"` (weighted `alpha` blending), and `"hybrid_rerank"` (two-stage retrieval with Pydantic-enforced LLM reranking), plus `'simple'` Unicode tokenization for cross-lingual queries (including Assamese, Hindi, and Spanish).
* **Resilient Model & Embedding Fallback (`gemini_helper.py`):** Automatically fails over across text models (`gemini-3.8-flash` -> `gemini-3.5-flash` -> `gemini-3.5-flash-lite` -> `gemini-3.1-flash-lite`) and embedding models (`gemini-embedding-001` -> `text-embedding-004`) with configurable 15-second timeouts.
* **Clean Console + File Telemetry:** Captures HTTP status codes, model latency (`ms`), embedding dimensions, and input/output token counts in `gemini_telemetry.log` without cluttering stdout.

## Repository Structure

```text
gemini-agentic-workflows/
├── docker-compose.yml                 # Spins up PostgreSQL 17 with pgvector locally
├── gemini_helper.py                   # Resilient Gemini LLM & embedding client with fallback
├── vector_database_helper_gemini.py   # pgvector table setup (HNSW + GIN), CRUD & 4-mode search
├── vectordb_rag_troubleshooting.py    # Multi-table Guardrailed RAG Jira + Confluence assistant
├── vectordb_semantic_search.py        # Semantic vectorization & similarity search benchmark
├── two_step_workflows.py              # Multi-step prompt chaining with Pydantic schemas
├── requirements.txt                   # Pinned Python dependencies
├── .env.example                       # Sanitized environment variable template
└── .gitignore                         # Blocks .env, .venv, and runtime telemetry logs
```

## Quickstart

### 1. Clone & Set Up Environment
```bash
git clone https://github.com<YOUR_USERNAME>/gemini-agentic-workflows.git
cd gemini-agentic-workflows

python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 2. Configure API Key & PostgreSQL Credentials
```bash
cp .env.example .env
# Add your GEMINI_API_KEY and chosen POSTGRES_PASSWORD inside .env
```

### 3. Run the Workflows & Monitor Telemetry
```bash
# Start local PostgreSQL 17 + pgvector
docker compose up -d

# Option A: Run the multi-table Guardrailed RAG troubleshooting assistant
python vectordb_rag_troubleshooting.py

# Option B: Run the semantic vector search benchmark
python vectordb_semantic_search.py

# Option C: Run the interactive 2-step prompt chaining workflows
python two_step_workflows.py

# Optional: tail telemetry logs in a split terminal pane
tail -f gemini_telemetry.log
```

## Refreshing & Updating `dba_architecture_standards` with Confluence Data

`vectordb_rag_troubleshooting.py` populates `dba_architecture_standards` idempotently when the table is empty (`COUNT(*) = 0`), storing each standard's domain category, troubleshooting content, `standard_id`, owner, and `confluence_url` inside a PostgreSQL `JSONB` metadata column.

* **Refreshing Sample Standards or Adding New Confluence URLs:** If you add new playbooks or update `confluence_url` metadata in `SAMPLE_STANDARDS`, drop `dba_architecture_standards` once so `ensure_tables_ready()` re-vectorizes and inserts the updated records on the next run:
  ```bash
  docker exec -it consensus_pgvector psql -U dba_admin -d consensus_db -c "DROP TABLE IF EXISTS dba_architecture_standards;"
  python vectordb_rag_troubleshooting.py
  ```
* **Inserting Individual Confluence Pages Programmatically:** You can ingest additional Confluence pages into `dba_architecture_standards` anytime using `store_vector_object()` from `vector_database_helper_gemini.py`:
  ```python
  from vector_database_helper_gemini import store_vector_object

  store_vector_object(
      title="Aurora PostgreSQL Logical Replication Cutover Guide",
      content="Verify wal_level=logical, monitor pg_stat_replication lag, and validate sequence sync before cutover.",
      category="Backup and Recovery",
      metadata={
          "standard_id": "STD-BKP-06",
          "owner": "Core DBRE",
          "confluence_url": "https://internal.corp",
      },
      table_name="dba_architecture_standards",
  )
  ```

## Deploying to AWS Aurora PostgreSQL

To switch the `pgvector` workflows from local Docker to **Amazon Aurora PostgreSQL**:
1. Provision an Aurora PostgreSQL cluster (`16+` or `17+`) with inbound TCP port `5432` allowed from your client IP.
2. Update `DB_HOST`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, and set `DB_SSLMODE=require` in your `.env` file.
3. Run `python vectordb_rag_troubleshooting.py`—`init_vector_table()` automatically enables `CREATE EXTENSION IF NOT EXISTS vector;` and builds the HNSW and GIN indexes on Aurora.

