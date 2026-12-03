# 3-Way Retrieval Benchmark Results — 2026-12-03

Results from `python benchmark_rag.py`, run from a laptop against:

| Target | Backend |
| :--- | :--- |
| `docker` | Local Docker PostgreSQL 17 + pgvector (`consensus_pgvector`) |
| `aurora` | AWS Aurora PostgreSQL 16.15, `db.t4g.medium`, `us-east-1` (`fde-pgvector-dev`), verify-full TLS, no connection pooling |
| `pinecone` | Pinecone Serverless, `aws/us-east-1`, index `dbre-knowledge-base` |

**Method:**
- Each query runs 3 times per backend.
- Each run does two searches, one after the other:
  - `dba_runbooks`: `hybrid`, top 3 (Pinecone runs this as `dense`).
  - `dba_architecture_standards`: `dense`, top 1.
- Latency covers both searches, including one Gemini embedding call (`gemini-embedding-001`, 768 dims) per search.
- There is no warm-up step.
- "Max (ms)" is the slowest of the 3 runs. The script labels it `p95_ms`.

## Raw Output

```text
Pinecone Serverless reachable (existing project indexes: ['dbre-knowledge-base']).

=== 3-Way Vector Retrieval Benchmark (Docker pgvector vs. AWS Aurora vs. Pinecone) ===

Query                                      | Target    | Avg (ms)  | Max (ms)  | Top Jira (Score)   | Top Std (Score)
---------------------------------------------------------------------------------------------------------------------
FATAL: remaining connection slots are r... | docker    | 613.87    | 773.36    | DBRE-142 (0.4308)  | STD-SEC-05 (0.7701)
FATAL: remaining connection slots are r... | aurora    | 4848.95   | 4966.62   | DBRE-142 (0.4308)  | STD-SEC-05 (0.7813)
FATAL: remaining connection slots are r... | pinecone  | 1577.56   | 2007.8    | DBRE-142 (0.8616)  | STD-SEC-05 (0.7701)
---------------------------------------------------------------------------------------------------------------------
ERROR 1205 (HY000): Lock wait timeout e... | docker    | 550.39    | 575.31    | DBRE-192 (0.4188)  | STD-PERF-02 (0.7713)
ERROR 1205 (HY000): Lock wait timeout e... | aurora    | 4753.72   | 4849.69   | DBRE-192 (0.4188)  | STD-PERF-02 (0.7849)
ERROR 1205 (HY000): Lock wait timeout e... | pinecone  | 1396.96   | 1420.89   | DBRE-192 (0.8377)  | STD-PERF-02 (0.7713)
---------------------------------------------------------------------------------------------------------------------
CREATE INDEX using hnsw fails with out ... | docker    | 495.12    | 499.98    | DBRE-159 (0.4611)  | STD-PERF-02 (0.7659)
CREATE INDEX using hnsw fails with out ... | aurora    | 4726.1    | 4803.87   | DBRE-159 (0.4611)  | STD-PERF-02 (0.7741)
CREATE INDEX using hnsw fails with out ... | pinecone  | 1313.83   | 1352.25   | DBRE-159 (0.9221)  | STD-PERF-02 (0.7659)
---------------------------------------------------------------------------------------------------------------------
SSL certificate verify failed on Aurora... | docker    | 489.07    | 494.65    | DBRE-231 (0.4432)  | STD-SEC-05 (0.8124)
SSL certificate verify failed on Aurora... | aurora    | 4639.41   | 4707.28   | DBRE-231 (0.4432)  | STD-SEC-05 (0.8246)
SSL certificate verify failed on Aurora... | pinecone  | 1326.88   | 1357.19   | DBRE-231 (0.8863)  | STD-SEC-05 (0.8124)
---------------------------------------------------------------------------------------------------------------------
What is the best pizza recipe in New York? | docker    | 508.1     | 547.72    | DBRE-104 (0.3285)  | STD-PERF-02 (0.6767)
What is the best pizza recipe in New York? | aurora    | 4689.87   | 4718.7    | DBRE-104 (0.3285)  | STD-PERF-02 (0.6702)
What is the best pizza recipe in New York? | pinecone  | 1308.42   | 1397.05   | DBRE-104 (0.6571)  | STD-PERF-02 (0.6767)
---------------------------------------------------------------------------------------------------------------------
```

Full query texts:
1. `FATAL: remaining connection slots are reserved for non-replication superuser connections`
2. `ERROR 1205 (HY000): Lock wait timeout exceeded; try restarting transaction`
3. `CREATE INDEX using hnsw fails with out of memory error`
4. `SSL certificate verify failed on Aurora endpoint`
5. `What is the best pizza recipe in New York?` *(off-topic control)*

## Averages Across All 5 Queries

| Target | Avg of 5 query averages (ms) | Excluding Q1 (ms) |
| :--- | ---: | ---: |
| docker | ~531 | ~511 |
| pinecone | ~1,385 | ~1,337 |
| aurora | ~4,732 | ~4,702 |

Aurora's average is about 4.2s above Docker's.

## Full Dense Ranking of `dba_runbooks` (Docker)

Follow-up run of `search_vector_objects(..., search_type="dense", top_k=10, table_name="dba_runbooks", db_target="docker")`:

| Rank | Q2: `ERROR 1205 … Lock wait timeout` | Score | Q5: pizza (off-topic) | Score |
| ---: | :--- | ---: | :--- | ---: |
| 1 | DBRE-192 PostgreSQL Deadlock Detected During Concurrent Batch Updates | 0.8377 | DBRE-104 Aurora MySQL High CPU & InnoDB Lock Wait Contention | 0.6571 |
| 2 | DBRE-104 Aurora MySQL High CPU & InnoDB Lock Wait Contention | 0.8293 | DBRE-184 PostgreSQL Missing Relation or Table Does Not Exist | 0.6531 |
| 3 | DBRE-142 PostgreSQL Connection Pool Exhaustion | 0.8136 | DBRE-142 PostgreSQL Connection Pool Exhaustion | 0.6478 |
| 4 | DBRE-171 IAM Database Authentication Token Expiration Failure | 0.8006 | DBRE-192 PostgreSQL Deadlock Detected During Concurrent Batch Updates | 0.6440 |
| 5 | DBRE-219 PostgreSQL Transaction ID Wraparound Warning | 0.7817 | DBRE-205 PostgreSQL Replication Slot Inactive Causing WAL Disk Bloat | 0.6355 |
| 6 | DBRE-159 pgvector HNSW Index Build Out-of-Memory Error | 0.7750 | DBRE-118 Aurora Replica Lag Spike During Heavy Read Traffic | 0.6318 |
| 7 | DBRE-205 PostgreSQL Replication Slot Inactive Causing WAL Disk Bloat | 0.7668 | DBRE-219 PostgreSQL Transaction ID Wraparound Warning | 0.6270 |
| 8 | DBRE-118 Aurora Replica Lag Spike During Heavy Read Traffic | 0.7655 | DBRE-171 IAM Database Authentication Token Expiration Failure | 0.6188 |
| 9 | DBRE-184 PostgreSQL Missing Relation or Table Does Not Exist | 0.7646 | DBRE-231 Aurora TLS Certificate Verification Failure | 0.6151 |
| 10 | DBRE-231 Aurora TLS Certificate Verification Failure | 0.7508 | DBRE-159 pgvector HNSW Index Build Out-of-Memory Error | 0.6050 |

## Findings

1. **All three backends return the same top Jira ticket and standard for every query.**
2. **Docker and Pinecone dense scores match exactly.** All 5 standards scores agree to 4 decimal places. Aurora's standards scores differ slightly (e.g. 0.7813 vs 0.7701), so its stored embeddings evidently differ a little from Docker's.
3. **The hybrid Jira score is exactly half the dense score.** Hybrid blends `0.5 × dense + 0.5 × sparse`. Strict `plainto_tsquery` (every word must match) gave a keyword score of 0 for every test query, so the hybrid score is half the dense score (e.g. 0.5 × 0.8616 = 0.4308).
4. **The off-topic query still scores high.** Pizza scored 0.6767 against STD-PERF-02 and 0.6571 against DBRE-104.
5. **A wrong-engine ticket won on Q2.** The MySQL `ERROR 1205` query ranked the PostgreSQL deadlock ticket DBRE-192 first, 0.0084 above the correct MySQL runbook DBRE-104. No score threshold can separate a match that close.
6. **The wrong playbook won on Q1.** The connection-slot query retrieved STD-SEC-05 rather than STD-CONN-01.
7. **Latency:**
   - Docker's ~0.5s is mostly the two Gemini embedding calls.
   - Pinecone adds two HTTPS round trips to us-east-1.
   - Aurora's extra ~4.2s most likely comes from opening a new verify-full TLS connection over the internet for each search. The password is cached in `_AURORA_PASSWORD_CACHE`, so Secrets Manager isn't hit during timed runs.
