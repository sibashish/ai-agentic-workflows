# Multi-Table Guardrailed RAG Blueprint (`vectordb_rag_troubleshooting.py`)

A reusable engineering reference documenting the architecture, core AI/database concepts, tools, and Python design patterns used to build the **Multi-Table Guardrailed RAG Troubleshooting Assistant**.

---

## 1. High-Level Execution Flow (7 Steps)

1. **Idempotent Database & Index Setup (`ensure_tables_ready`):** Connects to PostgreSQL 17, creates the `pgvector` extension, and initializes two collections (`dba_runbooks` and `dba_architecture_standards`) with `VECTOR(768)` columns, **HNSW** cosine indexes, and **GIN** full-text indexes—seeding sample data only if `COUNT(*) = 0`.
2. **Interactive Incident Capture (`run_multi_table_rag`):** Prompts the user in a continuous CLI loop for a database symptom (`exit`/`quit` to stop).
3. **Dual-Table Semantic Retrieval (RAG Step 1 — Retrieve):** Embeds the user's symptom into a 768-dimensional vector via `gemini-embedding-001` and executes two parallel cosine similarity (`<=>`) lookups (`top_k=2` on historical Jira fixes and `top_k=1` on internal domain standards).
4. **Three-Tier Pydantic Scope & Relevance Gate (`RelevanceCheck`):** Passes the symptom and candidate matches to `ask_gemini()` (`temperature=0.0`) to enforce three deterministic rules:
   * Reject off-topic queries (`is_valid_db_issue`).
   * Verify whether the matched domain standard truly applies (`relevant_standard_id`).
   * Filter out false-positive Jira tickets (`relevant_jira_ids`).
5. **Grounded Context Augmentation (RAG Step 2 — Augment):** Combines the user's original symptom, the verified internal domain playbook (with its Confluence URL), and any verified Jira runbooks into a single structured prompt.
6. **Cited Incident Synthesis (RAG Step 3 — Generate):** Calls `print_gemini()` (`temperature=0.1`) to stream a step-by-step troubleshooting plan that explicitly cites verified `[STD-...]` IDs, Confluence links, and `[DBRE-...]` Jira references without hallucinating internal policies.
7. **Background Telemetry Logging:** Records HTTP status codes, model latency (`ms`), embedding dimensions, and token usage silently into `gemini_telemetry.log`.

---

## 2. Tools & Core Concepts Applied

| **Component / Concept** | **Implementation Details** | **Why It Matters in Production** |
|---|---|---|
| **PostgreSQL 17 + `pgvector`** | Dockerized via `docker-compose.yml`, using `HNSW` cosine distance (`<=>`) and `'simple'` Unicode `GIN` full-text indexes. | Keeps relational data, `JSONB` metadata, and vector embeddings inside a single ACID-compliant database with zero ETL. |
| **Google GenAI SDK (`gemini_helper.py`)** | Wraps `gemini-3.8-flash` (with fallback tiers) and `gemini-embedding-001` with 15-second timeouts and file telemetry. | Prevents CLI hangs on transient API errors and keeps stdout clean for end users. |
| **Multi-Table Retrieval** | Queries `dba_runbooks` (past tickets) and `dba_architecture_standards` (domain playbooks) in parallel. | Guarantees structured architectural guidance even when no exact historical Jira ticket exists. |
| **JSONB Metadata Grounding** | Stores `jira_ref`, `standard_id`, `owner`, and `confluence_url` inside `JSONB` columns. | Enables clickable source citations and flexible attributes without altering table schemas. |
| **Out-of-Domain Guardrail** | Uses Pydantic (`BaseModel`) at `temperature=0.0` before final generation. | Stops **Unconditional Context Injection**—preventing the LLM from forcing database runbooks onto unrelated queries. |

---

## 3. Reusable Python Blueprints

### Pattern A: Idempotent Table Initialization & Row Check
Checks `to_regclass()` and existing row count before inserting embeddings so restarting your script never creates duplicate vectors.

```python
def get_table_row_count(table_name: str) -> int:
    with get_pg_connection(register_vec=False) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT to_regclass(%s);", (table_name,))
            reg = cur.fetchone()
            if reg is None or reg[0] is None:
                return 0
            cur.execute(f"SELECT COUNT(*) FROM {table_name};")
            row = cur.fetchone()
            return int(row[0]) if row else 0
```

### Pattern B: Three-Tier Pydantic Scope & Relevance Gate
Turns an LLM into a strict deterministic triage filter (`temperature=0.0`) to block off-topic queries and false-positive vector matches before synthesis.

```python
class RelevanceCheck(BaseModel):
    is_valid_db_issue: bool
    relevant_standard_id: str | None
    relevant_jira_ids: list[str]

gate: RelevanceCheck = ask_gemini(
    prompt=gate_prompt,
    system_instruction="You are a strict technical triage gatekeeper. Reject off-topic queries and loosely related matches.",
    temperature=0.0,
    response_schema=RelevanceCheck,
)

if not gate.is_valid_db_issue:
    print("\nOff-topic query detected: This assistant only handles database and cloud infrastructure troubleshooting.")
    continue
```

### Pattern C: Grounded Context Augmentation & Cited Generation (RAG Steps 2 & 3)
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

