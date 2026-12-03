# Multi-Table Guardrailed RAG Blueprint (`vectordb_rag_troubleshooting.py`)

A reusable engineering reference documenting the architecture, core AI/database concepts, tools, production ingestion pipelines, and Python design patterns used to build the **Multi-Table Guardrailed RAG Troubleshooting Assistant** across local Docker (`pgvector/pgvector:pg17`) and AWS Aurora PostgreSQL (`verify-full` TLS + AWS Secrets Manager).

---

## 1. High-Level Execution Flow (8 Steps)

1. **CLI Target Selection & Pre-Flight Reachability Check (`--db-target docker|aurora`):** Parses `--db-target` (defaulting to `docker` or `$DB_TARGET`), verifies TCP/TLS reachability within 5 seconds (`connect_timeout=5`), and surfaces actionable remediation commands if local Docker is stopped, Aurora is paused, or AWS STS credentials are expired.
2. **Idempotent Database & Index Setup (`ensure_tables_ready`):** Connects to PostgreSQL 17 / AWS Aurora, creates the `pgvector` extension, and initializes two collections (`dba_runbooks` with 10 multi-engine scenarios and `dba_architecture_standards` with 5 domain playbooks) with `VECTOR(768)` columns, **HNSW** cosine indexes, and **GIN** full-text indexes—seeding sample data only if `COUNT(*) = 0`.
3. **Combined Title + Content Vectorization (`store_vector_object`):** Concatenates `f"{title}\n{content}"` before calling `gemini-embedding-001` (`768` dimensions) so both error signatures in Jira subjects and root-cause details in runbook bodies are captured in the embedding.
4. **Interactive Incident Capture (`run_multi_table_rag`):** Prompts the engineer in a continuous CLI loop for a database symptom (`exit`/`quit` to stop).
5. **Dual-Table Hybrid + Dense Retrieval (RAG Step 1 — Retrieve):** Executes two targeted lookups in parallel:
   * **Hybrid Search (`search_type="hybrid"`, `top_k=3`) on `dba_runbooks`:** Blends sparse full-text keyword ranking (`ts_rank_cd` + `GIN`) with dense cosine similarity (`<=>` + `HNSW`) so exact error codes (e.g., `ORA-00942`, `DBRE-184`, `FATAL: remaining connection slots`) and semantic symptoms both surface reliably.
   * **Dense Semantic Search (`search_type="dense"`, `top_k=1`) on `dba_architecture_standards`:** Matches broad operational symptoms to the closest internal Confluence playbook.
6. **Three-Tier Pydantic Scope & Relevance Gate (`RelevanceCheck`):** Passes the symptom and raw candidates to `ask_gemini()` (`temperature=0.0`) **before printing any matches to stdout** to enforce three deterministic rules:
   * Reject off-topic queries (`is_valid_db_issue`).
   * Verify whether the matched domain standard truly applies (`relevant_standard_id`).
   * Filter out false-positive Jira tickets (`relevant_jira_ids`), printing `No relevant Jira IDs found.` when none pass.
7. **Grounded Context Augmentation & Cited Synthesis (RAG Steps 2 & 3 — Augment & Generate):** Combines the user's symptom with only the gate-approved internal playbook (with its Confluence URL) and verified Jira runbooks, streaming a step-by-step troubleshooting plan via `print_gemini()` (`temperature=0.1`) without fabricating policies or ticket IDs.
8. **Background Telemetry Logging:** Records HTTP status codes, model latency (`ms`), embedding dimensions, and token usage silently into `gemini_telemetry.log`.

---

## 2. Tools & Core Concepts Applied

| **Component / Concept** | **Implementation Details** | **Why It Matters in Production** |
|---|---|---|
| **PostgreSQL 17 / AWS Aurora + `pgvector`** | Supports `--db-target docker` (`localhost:5432`) and `--db-target aurora` (`sslmode=verify-full` with `certs/global-bundle.pem` + AWS Secrets Manager password lookup). | Runs seamlessly from local laptop development to production AWS Aurora with zero code changes and zero ETL. |
| **Hybrid Search (`HNSW` + `GIN`)** | Combines `HNSW` cosine distance (`<=>`) and `'simple'` Unicode `GIN` full-text search (`ts_rank_cd`) on `dba_runbooks` (`top_k=3`). | Captures exact SQL error codes and object names via keywords while preserving semantic matching on symptoms. |
| **Combined `title + content` Embeddings** | Embeds `f"{title}\n{content}"` into `VECTOR(768)` via `gemini-embedding-001`. | Ensures error codes and phrases in Jira titles (`ERROR: relation does not exist`) directly boost vector recall. |
| **Pre-Flight Health & Auth Checks** | Enforces `connect_timeout=5` and catches `OperationalError`, missing env vars, and expired AWS STS credentials cleanly. | Eliminates silent TCP hangs and cryptic stack traces during live incident response. |
| **Three-Tier Pydantic Guardrail** | Evaluates candidates via `RelevanceCheck` (`BaseModel`) at `temperature=0.0` before displaying or injecting context. | Stops **Unconditional Context Injection** and prevents unrelated top-K tickets from polluting incident guidance. |

---

## 3. How Both Tables Are Populated in Production

While local/dev mode seeds sample records idempotently when `COUNT(*) = 0`, a production DBRE deployment keeps both vector tables continuously synchronized from authoritative systems of record:

### A. Continuous Jira Ingestion (`dba_runbooks`)
* **Event-Driven Webhook + Scheduled Delta Sync:** A Jira webhook (triggered when a `DBRE` incident moves to `Resolved` / `Done`) or an hourly AWS Lambda / Kubernetes CronJob queries Jira's REST API (`updated >= -1h`).
* **Upsert & Re-Embedding Pipeline:** Extracts `issue_key` (`jira_ref`), `summary` (`title`), `description + root_cause_comment` (`content`), and `labels/engine/severity` (`metadata`), concatenates `f"{title}\n{content}"`, generates a fresh 768-dimension embedding via `gemini-embedding-001`, and upserts by `jira_ref` inside PostgreSQL so updated post-mortems replace stale vectors atomically.

### B. Confluence Playbook Sync (`dba_architecture_standards`)
* **Confluence REST API + Section-Level Chunking:** A scheduled sync job scans designated DBRE Confluence spaces (`Database Connectivity`, `Performance Tuning`, `Network`, `Backup & Recovery`, `Security`) using page `version.number` / `lastUpdated` timestamps.
* **Markdown Normalization & Metadata Grounding:** Converts Confluence storage XHTML to clean Markdown, splits long runbooks by `##` heading into self-contained chunks, embeds each section, and stores `standard_id`, `owner`, `page_version`, and canonical `confluence_url` in the `JSONB` metadata column for clickable citations.

---

## 4. Reusable Python Blueprints

### Pattern A: Pre-Flight Target Reachability & Credential Check (`--db-target docker|aurora`)
Validates database connectivity within 5 seconds and catches missing env vars or expired AWS STS tokens before starting the interactive loop.

```python
def verify_target_available(db_target: str) -> None:
    """Checks whether the selected PostgreSQL target (docker or aurora) is reachable before running."""
    import os
    import sys
    import psycopg

    try:
        with get_pg_connection(register_vec=False, db_target=db_target) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1;")
    except KeyError as missing_env:
        print(
            f"[ERROR] Missing required environment variable {missing_env} for target '{db_target}'.\n"
            f"        Export AURORA_DB_HOST and AURORA_SECRET_ARN (or check .env) and try again.",
            file=sys.stderr,
        )
        sys.exit(1)
    except psycopg.OperationalError:
        if db_target == "docker":
            host = os.getenv("DB_HOST", "localhost")
            port = os.getenv("DB_PORT", "5432")
            print(
                f"[ERROR] Expected local Docker PostgreSQL ('postgres-pgvector' at {host}:{port}) is not running or unreachable.\n"
                f"        Start it with:  docker compose up -d postgres-pgvector\n"
                f"        Or use Aurora:  python vectordb_rag_troubleshooting.py --db-target aurora",
                file=sys.stderr,
            )
        else:
            host = os.getenv("AURORA_DB_HOST", "<unset>")
            print(
                f"[ERROR] AWS Aurora PostgreSQL ({host}) is not reachable within 5s (cluster may be stopped or IP not whitelisted).\n"
                f"        Start it with:  aws rds start-db-cluster --db-cluster-identifier fde-pgvector-dev",
                file=sys.stderr,
            )
        sys.exit(1)
    except Exception as err:
        if "expired" in str(err).lower() or "credentials" in str(err).lower():
            print(
                "[ERROR] AWS STS session credentials are missing or expired.\n"
                "        Refresh your credentials with:  awsrefresh",
                file=sys.stderr,
            )
            sys.exit(1)
        raise
```

### Pattern B: Combined `title + content` Vectorization (`store_vector_object`)
Embeds both the title and body together so error codes in Jira summaries and troubleshooting steps in content reinforce each other.

```python
def store_vector_object(
    title: str,
    content: str,
    category: str = "general",
    metadata: dict[str, Any] | None = None,
    table_name: str = "vector_objects",
    dimensions: int = 768,
    db_url: str | None = None,
    db_target: DbTarget | None = None,
) -> int:
    """Vectorizes title + content and stores the record + metadata in PostgreSQL, returning its new ID."""
    vector = text_to_vector(f"{title}\n{content}", dimensions=dimensions)
    meta_payload = Jsonb(metadata or {})

    with get_pg_connection(db_url, db_target=db_target) as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                INSERT INTO {table_name} (title, category, content, metadata, embedding)
                VALUES (%s, %s, %s, %s, %s)
                RETURNING id;
                """,
                (title, category, content, meta_payload, vector),
            )
            row = cur.fetchone()
            if row is None:
                raise RuntimeError("Failed to retrieve inserted record ID.")
            new_id = int(row[0])
    conn.commit()
return new_id
```

### Pattern C: Hybrid Retrieval + Three-Tier Pydantic Gate (Post-Gate-Only Output)
Runs hybrid (`HNSW` + `GIN`) search (`top_k=3`) on `dba_runbooks` and dense search (`top_k=1`) on `dba_architecture_standards`, displaying only candidates verified by `RelevanceCheck`.

```python
runbook_hits = search_vector_objects(
    query_text=symptom,
    search_type="hybrid",
    top_k=3,
    table_name=RUNBOOKS_TABLE,
)
standard_hits = search_vector_objects(
    query_text=symptom,
    search_type="dense",
    top_k=1,
    table_name=STANDARDS_TABLE,
)

gate: RelevanceCheck = ask_gemini(
    prompt=gate_prompt,
    system_instruction="You are a strict technical triage gatekeeper. Reject off-topic queries and loosely related matches.",
    temperature=0.0,
    response_schema=RelevanceCheck,
)

if not gate.is_valid_db_issue:
    print("\nOff-topic query detected: This assistant only handles database and cloud infrastructure troubleshooting.")
    continue

allowed_ids = set(gate.relevant_jira_ids)
verified_jiras = [
    item for item in runbook_hits if item["metadata"].get("jira_ref") in allowed_ids
]
if verified_jiras:
    print(f"Relevant Jira IDs Found: {', '.join(gate.relevant_jira_ids)}")
else:
    print("No relevant Jira IDs found.")
```

### Pattern D: Grounded Context Augmentation & Cited Generation (RAG Steps 2 & 3)

Combines the user's raw query with verified database records and explicit citation constraints.
```python
augmented_prompt = (
    f"Reported Database Symptom:\n{symptom}\n\n"
    f"Verified Internal Domain Playbook:\n{standard_context}\n\n"
    f"Verified Historical Jira Runbooks:\n{jira_context}\n\n"
    "Instructions:\n"
    "1. Provide clear, step-by-step diagnostic and resolution steps for the reported symptom.\n"
    "2. Cite any verified standard IDs, Confluence links, and Jira IDs provided above.\n"
    "3. Do not fabricate internal policies or ticket numbers."
)

print_gemini(
    prompt=augmented_prompt,
    system_instruction="You are a Senior Database Reliability Engineer delivering grounded, actionable incident guidance.",
    temperature=0.1,
)
```
