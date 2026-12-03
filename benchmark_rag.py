import time
import statistics
from vectordb_rag_troubleshooting import (
    RUNBOOKS_TABLE,
    STANDARDS_TABLE,
    search_records,
    verify_target_available,
)

TEST_QUERIES = [
    "FATAL: remaining connection slots are reserved for non-replication superuser connections",
    "ERROR 1205 (HY000): Lock wait timeout exceeded; try restarting transaction",
    "CREATE INDEX using hnsw fails with out of memory error",
    "SSL certificate verify failed on Aurora endpoint",
    "What is the best pizza recipe in New York?",
]

TARGETS = ["docker", "aurora", "pinecone"]


def benchmark_retrieval(target: str, query: str, runs: int = 3) -> dict:
    latencies_ms = []
    runbook_hits = []
    standard_hits = []

    for _ in range(runs):
        t0 = time.perf_counter()
        runbook_hits = search_records(
            query_text=query,
            search_type="hybrid",
            top_k=3,
            table_name=RUNBOOKS_TABLE,
            vectordb_type=target,
        )
        standard_hits = search_records(
            query_text=query,
            search_type="dense",
            top_k=1,
            table_name=STANDARDS_TABLE,
            vectordb_type=target,
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000
        latencies_ms.append(elapsed_ms)

    top_jira = runbook_hits[0]["metadata"].get("jira_ref", "N/A") if runbook_hits else "N/A"
    top_jira_score = round(runbook_hits[0]["score"], 4) if runbook_hits else 0.0
    top_std = standard_hits[0]["metadata"].get("standard_id", "N/A") if standard_hits else "N/A"
    top_std_score = round(standard_hits[0]["score"], 4) if standard_hits else 0.0

    return {
        "avg_ms": round(statistics.mean(latencies_ms), 2),
        "p95_ms": round(max(latencies_ms), 2),
        "top_jira": f"{top_jira} ({top_jira_score})",
        "top_std": f"{top_std} ({top_std_score})",
    }


def main() -> None:
    for target in TARGETS:
        verify_target_available(target)

    print("\n=== 3-Way Vector Retrieval Benchmark (Docker pgvector vs. AWS Aurora vs. Pinecone) ===\n")
    header = f"{'Query':<42} | {'Target':<9} | {'Avg (ms)':<9} | {'Max (ms)':<9} | {'Top Jira (Score)':<18} | {'Top Std (Score)'}"
    print(header)
    print("-" * len(header))

    for query in TEST_QUERIES:
        short_q = (query[:39] + "...") if len(query) > 42 else query
        for target in TARGETS:
            res = benchmark_retrieval(target=target, query=query, runs=3)
            print(
                f"{short_q:<42} | {target:<9} | {res['avg_ms']:<9} | {res['p95_ms']:<9} | {res['top_jira']:<18} | {res['top_std']}"
            )
        print("-" * len(header))


if __name__ == "__main__":
    main()

