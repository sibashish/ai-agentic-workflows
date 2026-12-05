# AI Agentic Workflows & Multi-Backend Vector RAG Engine

A Python and cloud-infrastructure toolkit for **multi-table guardrailed Retrieval-Augmented Generation (RAG)**. The same RAG pipeline runs against three interchangeable vector backends:

| `--db-target` | Backend | Connection |
| :--- | :--- | :--- |
| `docker` *(default)* | Local PostgreSQL 17 + `pgvector` (`docker compose`) | `POSTGRES_*` env vars, `DB_SSLMODE` |
| `aurora` | AWS Aurora PostgreSQL 16 + `pgvector` (Terraform) | Password from Secrets Manager, `sslmode=verify-full` with the RDS global CA bundle |
| `pinecone` | Pinecone Serverless (768-dim, cosine) | `PINECONE_API_KEY`; each table maps to a namespace |

The relevance gate and answer synthesis can run on **Gemini or Claude** (`--llm-provider gemini|claude`), both behind the same fallback wrapper contract. Embeddings always use Gemini (Claude has no embedding model). A golden-set **eval suite** (`evals/`) measures the gate on either provider. The repo also ships a hardened **DBRE toolbox** container image built by GitHub Actions, and a Kubernetes pod manifest for running it on EKS.

## Architecture

```mermaid
flowchart TD
    U[User: database incident symptom] --> CLI["vectordb_rag_troubleshooting.py<br/>--db-target docker | aurora | pinecone<br/>--llm-provider gemini | claude"]

    CLI --> DISP{"Adapter dispatchers<br/>init_store · get_store_count<br/>store_record · search_records"}

    DISP -->|docker| PGH["helper/vector_database_helper_gemini.py"]
    DISP -->|aurora| PGH
    DISP -->|pinecone| PCH["helper/pinecone_vectordb_helper.py"]

    subgraph Local["Local Docker · PostgreSQL 17"]
        D1[(dba_runbooks)]
        D2[(dba_architecture_standards)]
    end
    subgraph AWS["AWS Aurora PostgreSQL 16 · verify-full TLS"]
        A1[(dba_runbooks)]
        A2[(dba_architecture_standards)]
        SM[Secrets Manager<br/>master password]
    end
    subgraph PC["Pinecone Serverless · dbre-knowledge-base"]
        P1[(namespace: dba_runbooks)]
        P2[(namespace: dba_architecture_standards)]
    end

    PGH -->|HNSW cosine + GIN full-text| Local
    PGH -->|HNSW cosine + GIN full-text| AWS
    PCH -->|dense cosine + metadata filter| PC

    DISP --> HITS["Unified hits<br/>{id, title, category, content, metadata, score}"]
    HITS --> GATE{"RelevanceCheck gate (Pydantic)<br/>is_valid_db_issue · relevant_standard_id · relevant_jira_ids"}
    GATE -->|off-topic| REJ[Reject query]
    GATE -->|verified context| SYN[Grounded synthesis:<br/>steps + cited STD IDs, Confluence URLs, Jira IDs]

    LLM{{"helper/llm.py<br/>ask_llm · print_llm<br/>provider = --llm-provider / LLM_PROVIDER"}}
    GEM{{"helper/gemini_helper.py<br/>ask_gemini · text_to_vector<br/>model fallback · 15s timeout"}}
    CLA{{"helper/claude_helper.py<br/>ask_claude<br/>Haiku 5.5 → Sonnet 5.5 fallback"}}
    GATE -.-> LLM
    SYN -.-> LLM
    LLM -.gemini.-> GEM
    LLM -.claude.-> CLA
    PGH -.embeddings / rerank.-> GEM
    PCH -.embeddings / rerank.-> GEM
    GEM -.telemetry.-> LOG[(gemini_telemetry.log)]
    CLA -.telemetry.-> LOG
```

### RAG Pipeline (`vectordb_rag_troubleshooting.py`)
1. **Retrieve from two collections:**
   - A `hybrid` search over `dba_runbooks` (past Jira fixes such as `DBRE-104`, with `jira_ref`, `engine` and `severity` metadata), top 3 results.
   - A `dense` search over `dba_architecture_standards` (domain playbooks such as `STD-CONN-01`, with `standard_id`, `owner` and `confluence_url` metadata), top 3 results. Playbook similarity scores sit in a narrow band, so the right playbook is often not the top hit; the gate picks at most one.
2. **Three-tier Pydantic gate (`RelevanceCheck`)**, on the selected LLM provider (Gemini at `temperature=0.0`; Claude at `CLAUDE_EFFORT`, since current Claude models don't accept `temperature`):
   - `is_valid_db_issue`: rejects off-topic prompts before any context is injected.
   - `relevant_standard_id`: picks the one candidate playbook whose own text names the symptom's category, or none. It judges by the categories a playbook lists, not by general relatedness.
   - `relevant_jira_ids`: drops Jira tickets that matched by similarity but don't fit the symptom.
3. **Grounded synthesis:** a Senior DBRE prompt that may cite only the standard IDs, Confluence URLs and Jira IDs that passed the gate.

When a collection is empty, `ensure_tables_ready()` seeds it: `SAMPLE_RUNBOOKS` (10 Jira runbooks, after asking you) and `SAMPLE_STANDARDS` (5 playbooks, automatically). Before anything runs, `verify_target_available()` checks the chosen backend and prints a specific fix if it is down (container not running, Aurora cluster stopped, expired STS credentials, missing API key).

### Helper Modules (`helper/`)
* **`llm.py`**: `ask_llm()` / `print_llm()` route the gate and synthesis to Gemini or Claude. The provider comes from the `provider` argument, then `LLM_PROVIDER`, then defaults to `gemini`. Same adapter idea as the vector-backend dispatchers.
* **`claude_helper.py`**
  - `ask_claude()` has the same contract as `ask_gemini()`: text, or a validated Pydantic object via `response_schema=` (uses `messages.parse`).
  - Tries `claude-haiku-5-5`, then `claude-sonnet-5-5` on an error, a refusal, or truncated output.
  - `temperature` is accepted but ignored; `CLAUDE_EFFORT` (`low`…`max`, default `low`) controls thinking depth and cost.
  - Logs model, latency, tokens, effort and stop reason to the same `gemini_telemetry.log`.
* **`gemini_helper.py`**
  - `ask_gemini()` tries text models in order: `gemini-3.8-flash` → `gemini-3.5-flash` → `gemini-3.5-flash-lite` → `gemini-3.1-flash-lite`. Each call has a 15-second timeout. Set `GEMINI_MODEL` to pin one model with no fallback (the eval suite pins `gemini-3.5-flash-lite`); a pinned model retries itself on rate limits and server errors (waits of 2, 5, 10 and 20 seconds), since the free tier allows about 15 requests a minute.
  - `text_to_vector()` uses `gemini-embedding-001` only (768 dimensions) and retries the same model on rate limits (429) and server errors, waiting 2, 5, 10 and 20 seconds. It never falls back to another embedding model, because vectors from different models can't be compared.
  - Embeddings are cached on disk in `.cache/embeddings.sqlite3` (gitignored), keyed by model, dimensions, task type and text. Repeat eval runs and re-seeding make no embedding API calls; the Gemini free tier allows 1,000 embedding requests per day. Set `EMBEDDING_CACHE=off` to disable.
  - Pass `response_schema=` to get validated Pydantic output.
  - Model, latency and token counts are logged to `gemini_telemetry.log`.
* **`vector_database_helper_gemini.py`**
  - `get_pg_connection()` connects to Docker or Aurora. Aurora uses a password fetched from Secrets Manager (and cached) plus verify-full TLS.
  - `init_vector_table()` runs `CREATE EXTENSION vector` and builds an HNSW (`vector_cosine_ops`, `m=16`, `ef_construction=64`) index and a GIN `to_tsvector('simple', …)` index.
  - Also provides `store_vector_object()`, `get_vector_object()`, and `search_vector_objects()` with four modes:
    - `dense`: cosine similarity with `<=>`.
    - `sparse`: keyword ranking with `ts_rank_cd`.
    - `hybrid`: a weighted blend of the two, controlled by `alpha`.
    - `hybrid_rerank`: hybrid candidates reranked by Gemini (always Gemini, regardless of `--llm-provider`).
* **`pinecone_vectordb_helper.py`**
  - The four adapter functions: `init_pinecone_store`, `get_pinecone_namespace_count`, `store_pinecone_object`, `search_pinecone_objects`.
  - Index lifecycle: create, describe, configure and drop.
  - Records: batch upsert, fetch, metadata update, delete, and namespace drop.
  - Record IDs are deterministic: the `jira_ref` or `standard_id` value.
  - Pinecone has no sparse index here, so the RAG dispatcher runs `sparse` and `hybrid` queries as `dense`.

To plug in another vector database (Qdrant, Weaviate, OpenSearch, …), see [`docs/how_to_add_a_new_vector_database_in_backend.md`](docs/how_to_add_a_new_vector_database_in_backend.md).

## 3-Way Retrieval Benchmark (`benchmark_rag.py`)

`benchmark_rag.py` runs the RAG agent's exact retrieval path against **Docker pgvector, AWS Aurora and Pinecone** for five queries:
- Postgres connection-slot exhaustion
- MySQL lock wait timeout
- HNSW build out of memory
- Aurora SSL verify failure
- An off-topic pizza question (a negative control)

Each query runs 3 times. For each backend and query, the script reports average and max latency for the combined runbook (hybrid, top 3) and standard (dense, top 1; the RAG agent now retrieves the top 3) searches, plus the top Jira and standard hit with its score. Latency includes the Gemini embedding call for each search.

```bash
python benchmark_rag.py   # all three backends must be reachable
```

**Latest results (2026-12-03):** run from a laptop against local Docker, Aurora `db.t4g.medium` in `us-east-1`, and Pinecone Serverless in `aws/us-east-1`.

| Query | Target | Avg (ms) | Max (ms) | Top Jira (Score) | Top Std (Score) |
| :--- | :--- | ---: | ---: | :--- | :--- |
| `FATAL: remaining connection slots are reserved…` | docker | 613.87 | 773.36 | DBRE-142 (0.4308) | STD-SEC-05 (0.7701) |
| | aurora | 4848.95 | 4966.62 | DBRE-142 (0.4308) | STD-SEC-05 (0.7813) |
| | pinecone | 1577.56 | 2007.80 | DBRE-142 (0.8616) | STD-SEC-05 (0.7701) |
| `ERROR 1205 (HY000): Lock wait timeout exceeded…` | docker | 550.39 | 575.31 | DBRE-192 (0.4188) | STD-PERF-02 (0.7713) |
| | aurora | 4753.72 | 4849.69 | DBRE-192 (0.4188) | STD-PERF-02 (0.7849) |
| | pinecone | 1396.96 | 1420.89 | DBRE-192 (0.8377) | STD-PERF-02 (0.7713) |
| `CREATE INDEX using hnsw fails with out of memory` | docker | 495.12 | 499.98 | DBRE-159 (0.4611) | STD-PERF-02 (0.7659) |
| | aurora | 4726.10 | 4803.87 | DBRE-159 (0.4611) | STD-PERF-02 (0.7741) |
| | pinecone | 1313.83 | 1352.25 | DBRE-159 (0.9221) | STD-PERF-02 (0.7659) |
| `SSL certificate verify failed on Aurora endpoint` | docker | 489.07 | 494.65 | DBRE-231 (0.4432) | STD-SEC-05 (0.8124) |
| | aurora | 4639.41 | 4707.28 | DBRE-231 (0.4432) | STD-SEC-05 (0.8246) |
| | pinecone | 1326.88 | 1357.19 | DBRE-231 (0.8863) | STD-SEC-05 (0.8124) |
| `What is the best pizza recipe in New York?` *(off-topic)* | docker | 508.10 | 547.72 | DBRE-104 (0.3285) | STD-PERF-02 (0.6767) |
| | aurora | 4689.87 | 4718.70 | DBRE-104 (0.3285) | STD-PERF-02 (0.6702) |
| | pinecone | 1308.42 | 1397.05 | DBRE-104 (0.6571) | STD-PERF-02 (0.6767) |

The raw output, full dense rankings and per-backend averages are in [`docs/benchmark-results-2026-12-03.md`](docs/benchmark-results-2026-12-03.md).

**What the numbers show:**
- **All three backends return the same top hit for every query.** Retrieval quality doesn't depend on which backend you use.
- **The off-topic query still scores high.** Its top standard scores ~0.67–0.68, against 0.77–0.82 for real incidents, so the gap a score threshold would have to separate is only about 0.1. On Pinecone (dense only), even its top Jira match scores 0.66. This is why the `RelevanceCheck` gate exists.
- **Jira scores aren't comparable across backends.** Docker and Aurora report a `hybrid` score: an `alpha=0.5` blend of cosine similarity and `ts_rank_cd`, which is near zero for symptoms written in plain prose. Pinecone reports pure cosine similarity.
- **Vector search alone can pick the wrong playbook.** The connection-slot query retrieves STD-SEC-05 rather than STD-CONN-01, which is another case for the gate.
- **Latency includes Gemini embedding calls**, two per run. Docker's ~0.5s is mostly the embedding calls. Aurora's ~4.7s is mostly opening a new verify-full TLS connection over the internet for each search.

## Gate Evals (`evals/`)

`evals/test_triage_gate.py` runs 31 golden cases from `evals/triage_golden.json` through retrieval and the `RelevanceCheck` gate and checks aggregate thresholds. The cases cover paraphrases, the benchmark queries, MySQL-vs-PostgreSQL traps, engines with no runbook, and off-topic prompts, plus 6 held-out `hold-*` cases that are never used to tune the prompt. See the [evals guide](docs/llm-evals-guide.md#9-how-this-repo-does-it) for the held-out experiment that motivated them.

```bash
RUN_EVALS=1 pytest -s                        # Gemini gate, docker backend
RUN_EVALS=1 LLM_PROVIDER=claude pytest -s    # Claude gate
```

**Current Docker baselines (2026-12-05, 31 cases including 6 held-out, Gemini pinned to `gemini-3.5-flash-lite`).** Committed in `evals/results/latest-docker.json` and `latest-docker-claude.json`:

| Metric | Threshold | Gemini flash-lite | Claude Haiku 5.5 |
| :--- | :--- | ---: | ---: |
| Scope accuracy | ≥ 95% | **93.5% ❌** | 96.8% |
| Jira recall | ≥ 80% | 100% | 100% |
| Wrong-engine ticket shown | ≤ 10% | 0% | 0% |
| Standard precision | ≥ 80% | 81.8% | 92.9% |
| Standard recall | ≥ 70% | 100% | 100% |
| Playbook attached (info) | | 91.7% | 56.0% |
| Tests passed | | 5 / 6 | 6 / 6 |

- **Known failure, left visible on purpose.** Gemini flash-lite rejects a Kubernetes question (`norun-k8s`) and the held-out Elasticsearch question (`hold-elastic`) as off-topic. The threshold was not lowered to hide it.
- **Gemini over-attaches the performance playbook** (`STD-PERF-02`) to the pg_wal, MongoDB, Redis and held-out Cassandra questions, so its precision sits just above the floor.
- **A cross-encoder reranker (`RERANKER=bge`) fixes ranking, not the gate.** It ranks the expected ticket first in 14/14 cases (vector search 13/14) and a wrong-engine ticket first in 1/6 traps (vector search 3/6), but gate results stayed within run-to-run variance. Details in [`docs/rerankers-explained.md`](docs/rerankers-explained.md#5-results).
- **Claude also varies between identical runs.** This run missed `norun-k8s` and `hold-cassandra`; an identical earlier run passed every case. Expect 2–3 cases to move between runs on either provider.

**Previous baselines (2026-12-03, 25 cases, top-3 playbook retrieval).** Pinecone and Aurora results files are still these; Docker was re-run on the 31-case set above:

| Metric | Threshold | Gemini Docker | Gemini Pinecone | Gemini Aurora | Claude Haiku 5.5 (all 3 backends) |
| :--- | :--- | ---: | ---: | ---: | ---: |
| Scope accuracy | ≥ 95% | 96% | 96% | 96% | 100% |
| Jira recall | ≥ 80% | 100% | 100% | 100% | 100% |
| Wrong-engine ticket shown | ≤ 10% | 0% | 0% | 0% | 0% |
| Standard precision | ≥ 80% | 88.2% | 88.2% | 82.4% | 100% |
| Standard recall | ≥ 70% | 100% | 100% | 100% | 100% |
| Playbook attached (info) | | 89% | 89% | 89% | 45% |
| Tests passed | | 6 / 6 | 6 / 6 | 6 / 6 | 6 / 6 |

- **Top-3 playbook retrieval.** The standards search now returns 3 candidates and the gate picks one or none. Playbook similarity scores sit in a narrow band, and the right playbook was ranked 2nd or 3rd for queries like "too many clients" and "connection slots reserved". Before this change, a Gemini run on Pinecone failed standard precision (78.6%).
- **Gemini over-attaches.** With 3 candidates it attaches a playbook to almost every valid query, and in every run it wrongly gives the performance playbook to a pg_wal disk-space query and a playbook to a MongoDB query. Claude attaches only when the playbook's scope fits. All Gemini calls in these runs were answered by its fallback models (`gemini-3.5-flash-lite`, a few `gemini-3.1-flash-lite`).
- **Aurora's playbook embeddings differ slightly from Docker's and Pinecone's** (same text, cosine similarity about 0.98 between copies), so near-tied playbooks rank in a different order there. That explains Gemini's lower precision on Aurora. Ticket retrieval is identical on all three backends.

**History: one gate-prompt change (docker backend, top-1 playbook retrieval):**

| Metric | Threshold | Gemini before | Gemini after | Claude Haiku 5.5 before | Claude Haiku 5.5 after |
| :--- | :--- | ---: | ---: | ---: | ---: |
| Scope accuracy | ≥ 95% | 96% | 96% | 100% | 100% |
| Jira recall | ≥ 80% | 100% | 100% | 100% | 100% |
| Wrong-engine ticket shown | ≤ 10% | **16.7% ❌** | 0% * | 0% | 0% |
| Standard precision | ≥ 80% | **78.6% ❌** | 91.7% | 100% | 100% |
| Standard recall | ≥ 70% | 100% | 100% | 75% | **100%** |
| Tests passed | | 4 / 6 | **6 / 6** | 6 / 6 | **6 / 6** |
| Time / cost for 25 cases | | ~7 min / free tier | ~3 min / free tier | ~1 min / $0.006 | ~1 min / < $0.01 |

"Before" is the original gate prompt; "after" tells the gate to attach a playbook whenever the symptom is within the scope the playbook lists. Both columns are scored with the same labels. Claude results are at effort `medium`; at `low` its recall went from 88% to 100%, with all thresholds passing in both runs.

- **The prompt change fixed Claude's playbook recall** (75% → 100%) without any loss of precision.
- **\* Gemini's wrong-engine fix is probably luck, not the prompt.** The change didn't touch the Jira rule, and in both Gemini runs every gate call was answered by the fallback model `gemini-3.5-flash-lite`, because the primary models returned errors. A single case (MySQL `ERROR 1146` shown the PostgreSQL ticket DBRE-184) flips this metric between 0% and 16.7%. Repeat runs are needed before claiming a fix; the engine metadata filter on the roadmap is the structural fix.
- **Gemini still over-attaches playbooks**, e.g. the performance playbook for a "too many clients" error.

After the metrics report, each run prints a comparison with the committed baseline (`evals/compare_baseline.py`): per-metric bars, the change, threshold status, and every case that flipped. The baseline is the committed version of each results file in `evals/results/`; the guide explains when to update it.

Details, the full metric list and step-by-step run instructions are in [`docs/llm-evals-guide.md`](docs/llm-evals-guide.md).

## Repository Structure

```text
ai-agentic-workflows/
├── vectordb_rag_troubleshooting.py   # Multi-table guardrailed RAG agent + backend dispatchers (--db-target)
├── benchmark_rag.py                  # 3-way retrieval latency/relevance benchmark
├── pinecone_operations_demo.py       # 7-step Pinecone CRUD lifecycle demo on a temporary sandbox index
├── vectordb_semantic_search.py       # pgvector seeding + interactive semantic error lookup
├── two_step_workflows.py             # Multi-step prompt chaining with Pydantic schemas
├── helper/
│   ├── llm.py                           # Provider dispatcher: ask_llm / print_llm (gemini | claude)
│   ├── gemini_helper.py                 # Gemini LLM + embedding client with fallback & telemetry
│   ├── claude_helper.py                 # Claude LLM client (Haiku → Sonnet fallback, structured output)
│   ├── reranker_helper.py               # Optional bge cross-encoder reranker for Jira candidates
│   ├── vector_database_helper_gemini.py # pgvector (Docker/Aurora) setup, CRUD & 4-mode search
│   └── pinecone_vectordb_helper.py      # Pinecone Serverless adapter, lifecycle & CRUD
├── evals/                            # Golden-set gate eval (triage_golden.json, test_triage_gate.py, compare_baseline.py, results/)
├── pytest.ini                        # Adds repo root to the import path for evals
├── docker-compose.yml                # postgres-pgvector (pg17) + dbre-toolbox (profile: tools)
├── docker/dbre-toolbox/              # Hardened DBRE toolbox image + Aurora TLS connectivity check
├── k8s/dbre-ops-pod.yaml             # EKS pod running the toolbox under an IRSA service account
├── terraform/
│   ├── modules/aurora-pgvector/      # Aurora cluster, subnet group, SG, parameter group
│   └── environments/dev/             # Dev env: S3 remote state, assume-role, FinOps tags
├── .github/workflows/build-dbre-toolbox.yml  # Build, smoke-test & push multi-arch toolbox image
├── certs/global-bundle.pem           # AWS RDS global CA bundle (verify-full TLS)
├── docs/                             # Runbooks & architecture guides
├── requirements.txt
└── .env.example
```

## Quickstart

### 1. Environment
```bash
git clone https://github.com/sibashish/ai-agentic-workflows.git
cd ai-agentic-workflows

python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env   # set GEMINI_API_KEY, POSTGRES_PASSWORD, and (optionally) ANTHROPIC_API_KEY / PINECONE_API_KEY / AURORA_* vars
```

### 2. Run the RAG Agent Against Any Backend
```bash
# Local Docker pgvector (default)
docker compose up -d postgres-pgvector
python vectordb_rag_troubleshooting.py --db-target docker

# AWS Aurora (requires AURORA_DB_HOST, AURORA_SECRET_ARN and valid AWS credentials)
python vectordb_rag_troubleshooting.py --db-target aurora

# Pinecone Serverless (requires PINECONE_API_KEY)
python vectordb_rag_troubleshooting.py --db-target pinecone
```
You can also set the target with the `DB_TARGET` env var instead of `--db-target`.

To run the gate and synthesis on Claude instead of Gemini (requires `ANTHROPIC_API_KEY`; embeddings stay on Gemini):
```bash
python vectordb_rag_troubleshooting.py --db-target docker --llm-provider claude   # or set LLM_PROVIDER=claude

# Optional: rerank Jira candidates with a local cross-encoder before the gate (~2 GB model download on first use)
pip install -r requirements-reranker.txt
python vectordb_rag_troubleshooting.py --db-target docker --reranker bge           # or set RERANKER=bge
```

### 3. Other Workflows
```bash
python benchmark_rag.py             # 3-way benchmark
python pinecone_operations_demo.py  # Pinecone lifecycle demo (creates & drops dbre-demo-sandbox)
python vectordb_semantic_search.py  # Semantic search on local pgvector
python two_step_workflows.py        # Prompt-chaining workflows
RUN_EVALS=1 pytest -s               # Gate eval (add LLM_PROVIDER=claude or EVAL_DB_TARGET=pinecone)

tail -f gemini_telemetry.log        # LLM/embedding telemetry (kept off stdout)
```

### Environment Variables

| Variable | Used by |
| :--- | :--- |
| `GEMINI_API_KEY`, `GEMINI_LOG_FILE` | All Gemini calls; the log file also receives Claude telemetry |
| `ANTHROPIC_API_KEY`, `LLM_PROVIDER`, `CLAUDE_EFFORT` | Claude calls; default LLM provider (`gemini`); Claude effort (`low`) |
| `RUN_EVALS`, `EVAL_DB_TARGET` | Enable the eval suite; its vector backend (`docker`) |
| `GEMINI_MODEL` | Pin one Gemini model, no fallback (evals default to `gemini-3.5-flash-lite`) |
| `RERANKER`, `RERANKER_MODEL`, `RERANKER_REVISION`, `RERANK_FETCH_K`, `HF_HUB_OFFLINE` | Optional cross-encoder for Jira candidates (`off`; `bge` = `BAAI/bge-reranker-v2-m3`, pinned revision; 9 candidates reranked to 3); `HF_HUB_OFFLINE=1` skips the Hub check once cached |
| `EMBEDDING_CACHE` | Embedding cache file (`.cache/embeddings.sqlite3`), or `off` |
| `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`, `DB_HOST`, `DB_PORT`, `DB_SSLMODE` (or `DATABASE_URL`) | `docker` target |
| `AURORA_DB_HOST`, `AURORA_SECRET_ARN`, `AURORA_DB_PORT`, `AURORA_DB_NAME`, `AURORA_DB_USER`, `AURORA_SSL_ROOT_CERT`, `AWS_REGION` | `aurora` target |
| `PINECONE_API_KEY`, `PINECONE_INDEX_NAME`, `PINECONE_CLOUD`, `PINECONE_REGION` | `pinecone` target |
| `DB_TARGET`, `DB_CONNECT_TIMEOUT` | Default backend; Postgres connect timeout (5s) |

## Refreshing `dba_architecture_standards`

Seeding is idempotent: it only happens when the collection is empty. After you edit `SAMPLE_STANDARDS`, drop the collection so the next run re-embeds it:
```bash
# Docker / Aurora
docker exec -it consensus_pgvector psql -U dba_admin -d consensus_db -c "DROP TABLE IF EXISTS dba_architecture_standards;"
```
For Pinecone, clear the namespace with `drop_pinecone_namespace("dba_architecture_standards")`.

To ingest an individual Confluence page:
```python
from helper.vector_database_helper_gemini import store_vector_object

store_vector_object(
    title="Aurora PostgreSQL Logical Replication Cutover Guide",
    content="Verify wal_level=logical, monitor pg_stat_replication lag, and validate sequence sync before cutover.",
    category="Backup and Recovery",
    metadata={"standard_id": "STD-BKP-06", "owner": "Core DBRE", "confluence_url": "https://internal.corp"},
    table_name="dba_architecture_standards",
    db_target="docker",  # or "aurora"
)
```

## Infrastructure

### AWS Aurora PostgreSQL via Terraform (`terraform/`)
The `aurora-pgvector` module provisions:
- An Aurora PostgreSQL cluster (`16.15` by default) named `fde-pgvector-<env>`. The master password is managed in Secrets Manager and storage is encrypted.
- A DB subnet group.
- A security group that opens TCP 5432 only to `allowed_cidr_blocks`.
- A cluster parameter group with `rds.force_ssl=1` and a 64 MB `work_mem` for vector operations.

`ignore_changes` on `engine_version` stops Terraform from trying to undo AWS's automatic minor-version upgrades.

The `dev` environment:
- Keeps state in an S3 backend (with `use_lockfile`).
- Runs as `TerraformDeployRole` through `assume_role`.
- Applies FinOps `default_tags` (Project, Environment, CostCenter, Owner, ManagedBy) to every resource.
- Uses a single public `db.t4g.medium` writer in the default VPC.

```bash
cd terraform/environments/dev
terraform init -backend-config="bucket=$TF_STATE_BUCKET"
terraform apply -var="assume_role_arn=$TF_ROLE_ARN" -var="my_ip_cidr=$MY_IP_CIDR"
terraform output   # writer_endpoint → AURORA_DB_HOST, master_secret_arn → AURORA_SECRET_ARN

# Pause compute between sessions
aws rds stop-db-cluster  --db-cluster-identifier fde-pgvector-dev
aws rds start-db-cluster --db-cluster-identifier fde-pgvector-dev
```
On first connect, `init_vector_table()` creates the `vector` extension and the indexes.

### DBRE Toolbox Image (`docker/dbre-toolbox/`)
A `python:3.12-slim-bookworm` image containing:
- `psql`, `mysql`, AWS CLI v2 and `jq`.
- `boto3`, `psycopg` and `pymysql`.
- The RDS global CA bundle, with `PGSSLMODE=verify-full` set.

It runs as the non-root user `dbre` (UID 1000). The default command, `db_connect_check.py`, fetches the Aurora password from Secrets Manager and reports the server version and TLS version.
```bash
docker compose --profile tools run --rm dbre-toolbox   # uses ~/.aws read-only; DB_HOST → postgres-pgvector
```

### CI/CD (`.github/workflows/build-dbre-toolbox.yml`)
**Triggers:**
- A push to `main` that touches `docker/dbre-toolbox/**`, the CA bundle or the workflow file.
- A weekly cron (Mondays 06:00 UTC). This run uses `no-cache` so base-OS security patches get picked up.
- Manual dispatch.

**Pipeline:**
1. Build a local test image.
2. Smoke-test it: runs as non-root, the CLI binaries work, the CA bundle is present, and `db_connect_check.py` passes.
3. Push a multi-arch (`amd64` + `arm64`) image to Docker Hub tagged `latest` and `sha-<commit>`.

Requires the `DOCKERHUB_USERNAME` and `DOCKERHUB_TOKEN` secrets.

### Kubernetes (`k8s/dbre-ops-pod.yaml`)
Creates the `database-ops` namespace, an IRSA-annotated `dbre-ops-sa` service account (`DBREOpsPodRole`), and a long-running `dbre-ops-toolbox` pod. The pod has a non-root security context, CPU and memory limits, and the Aurora env vars. Substitute `${AWS_ACCOUNT_ID}`, `${AURORA_DB_HOST}` and `${AURORA_SECRET_ARN}` before applying:
```bash
envsubst < k8s/dbre-ops-pod.yaml | kubectl apply -f -
kubectl exec -it -n database-ops dbre-ops-toolbox -- python3 /opt/dbre/db_connect_check.py
```

## Documentation

| Guide | Topic |
| :--- | :--- |
| [`rag-architecture-blueprint.md`](docs/rag-architecture-blueprint.md) | RAG architecture design |
| [`llm-evals-guide.md`](docs/llm-evals-guide.md) | What LLM evals are, their components, and how this repo's gate eval works |
| [`rerankers-explained.md`](docs/rerankers-explained.md) | Reranker types, the bge cross-encoder for Jira candidates (design, results, Hugging Face setup), and other accuracy techniques |
| [`claude_code_cheatsheet.md`](docs/claude_code_cheatsheet.md) | Claude Code setup, commands, techniques, parallel work, MCP and GitHub |
| [`how_to_add_a_new_vector_database_in_backend.md`](docs/how_to_add_a_new_vector_database_in_backend.md) | Adapter pattern for new vector backends |
| [`pinecone-vectordb-architecture-and-operations.md`](docs/pinecone-vectordb-architecture-and-operations.md) | Pinecone architecture & operations |
| [`terraform-aurora-pgvector-runbook.md`](docs/terraform-aurora-pgvector-runbook.md) | End-to-end Aurora provisioning runbook |
| [`aurora-finops-cost-management.md`](docs/aurora-finops-cost-management.md) | Aurora running/stopped/destroyed cost guidance |
| [`aws-iam-assumerole-best-practices.md`](docs/aws-iam-assumerole-best-practices.md) | IAM role impersonation |
| [`docker-dbre-toolbox-and-cicd.md`](docs/docker-dbre-toolbox-and-cicd.md) | Toolbox image & CI/CD pipeline |
