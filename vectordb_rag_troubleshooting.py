from pydantic import BaseModel
from gemini_helper import ask_gemini, print_gemini
from vector_database_helper_gemini import (
    get_pg_connection,
    init_vector_table,
    search_vector_objects,
    store_vector_object,
)

TABLE_NAME = "dba_runbooks"

SAMPLE_RUNBOOKS = [
    (
        "Aurora MySQL High CPU & InnoDB Lock Wait Contention",
        "Investigate InnoDB row lock waits using performance_schema.data_lock_waits and SHOW ENGINE INNODB STATUS. "
        "Often caused by unindexed UPDATE queries or long-running batch jobs blocking OLTP transactions.",
        "aurora-mysql",
        {"engine": "Aurora MySQL 8.0", "severity": 1, "jira_ref": "DBRE-104"},
    ),
    (
        "Aurora Replica Lag Spike During Heavy Read Traffic",
        "Check Aurora ReplicaLag in CloudWatch alongside BufferPoolHitRatio. Triggered by large analytical "
        "table scans on reader nodes or heavy DDL replication replay.",
        "aurora-mysql",
        {"engine": "Aurora MySQL 8.0", "severity": 2, "jira_ref": "DBRE-118"},
    ),
    (
        "PostgreSQL Connection Pool Exhaustion (FATAL: remaining connection slots)",
        "Resolve 'FATAL: remaining connection slots are reserved' by inspecting pg_stat_activity for idle-in-transaction "
        "sessions and routing serverless apps through PgBouncer or AWS RDS Proxy.",
        "postgres",
        {"engine": "PostgreSQL 16/17", "severity": 1, "jira_ref": "DBRE-142"},
    ),
    (
        "pgvector HNSW Index Build Out-of-Memory Error",
        "When CREATE INDEX USING hnsw fails or spills to disk temp files, increase maintenance_work_mem to at least 1GB "
        "for the session before building high-dimensional vector indexes.",
        "postgres",
        {"engine": "PostgreSQL 17", "severity": 3, "jira_ref": "DBRE-159"},
    ),
    (
        "IAM Database Authentication Token Expiration Failure",
        "Verify AWS Secrets Manager rotation permissions and ensure connection pools refresh SSL/TLS IAM auth tokens "
        "before the 15-minute expiration window.",
        "security",
        {"engine": "Multi-Engine", "severity": 2, "jira_ref": "DBRE-171"},
    ),
]


class RelevanceCheck(BaseModel):
    relevant_jira_ids: list[str]


def get_existing_row_count() -> int:
    """Returns the current row count in dba_runbooks, or 0 if the table does not exist yet."""
    with get_pg_connection(register_vec=False) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT to_regclass(%s);", (TABLE_NAME,))
            row = cur.fetchone()
            if row is None or row[0] is None:
                return 0
            cur.execute(f"SELECT COUNT(*) FROM {TABLE_NAME};")
            count_row = cur.fetchone()
            return int(count_row[0]) if count_row else 0


def prompt_populate_table() -> None:
    """Asks whether to populate the pgvector table, skipping if already populated or declined."""
    init_vector_table(table_name=TABLE_NAME, dimensions=768)
    existing_count = get_existing_row_count()

    print(f"Table '{TABLE_NAME}' currently has {existing_count} record(s).")
    choice = input("Would you like to populate the table with sample DBA runbooks? (yes/no): ").strip().lower()

    if choice not in ("y", "yes"):
        print("Skipping table population. Using existing records.\n")
        return

    if existing_count > 0:
        print(f"Table '{TABLE_NAME}' is already populated ({existing_count} rows). No action taken.\n")
        return

    print("Vectorizing and inserting DBA runbooks into pgvector...")
    for title, content, category, meta in SAMPLE_RUNBOOKS:
        obj_id = store_vector_object(
            title=title,
            content=content,
            category=category,
            metadata=meta,
            table_name=TABLE_NAME,
        )
        print(f"  Stored ID={obj_id} [{meta['jira_ref']}] -> {title}")
    print("Population complete.\n")


def run_rag_troubleshooting() -> None:
    """Searches pgvector for matching Jira IDs and calls print_gemini directly on the user's query string."""
    print("--- Hybrid Vector Jira Lookup + Direct Gemini Troubleshooting (Type 'exit' to quit) ---")

    while True:
        symptom = input("\nEnter the symptom of the database error: ").strip()
        if not symptom or symptom.lower() in ("exit", "quit", "q"):
            print("Exiting troubleshooting assistant.")
            break

        # 1. Semantic search on pgvector for top 2 closest historical Jira tickets
        matches = search_vector_objects(
            query_text=symptom,
            search_type="dense",
            top_k=2,
            table_name=TABLE_NAME,
        )

        print("\nTop 2 Semantic Search Matches from pgvector:")
        for rank, item in enumerate(matches, start=1):
            jira_id = item["metadata"].get("jira_ref", "N/A")
            print(f"  #{rank}: [{jira_id}] {item['title']} (Similarity Score: {item['score']})")

        # 2. Verify whether any returned Jira ticket truly applies to the user's symptom
        candidate_context = "\n\n".join(
            f"Jira ID: {m['metadata'].get('jira_ref', 'N/A')}\nTitle: {m['title']}\nContent: {m['content']}"
            for m in matches
        )

        gate_result: RelevanceCheck = ask_gemini(
            prompt=(
                f"User Symptom: '{symptom}'\n\n"
                f"Candidate Jira Runbooks:\n{candidate_context}\n\n"
                f"Return ONLY the Jira IDs from the candidates above that genuinely solve the user's "
                f"exact database engine and error symptom. If none truly solve it, return an empty list []."
            ),
            system_instruction="You are a strict technical triage filter. Do not include loosely related tickets.",
            temperature=0.0,
            response_schema=RelevanceCheck,
        )

        # 3. Display Jira IDs (or 'No relevant Jiras found') + direct Gemini troubleshooting on symptom
        if gate_result.relevant_jira_ids:
            print(f"\nRelevant Jira IDs Found: {', '.join(gate_result.relevant_jira_ids)}")
            print("\nHere is some useful information:\n")
        else:
            print("\nNo relevant Jiras found, but here is some useful information:\n")

        print_gemini(
            prompt=symptom,
            system_instruction="You are a Senior Database Reliability Engineer. Provide clear, practical root causes and troubleshooting steps.",
            temperature=0.2,
        )

        print("\n" + "-" * 65)


if __name__ == "__main__":
    prompt_populate_table()
    run_rag_troubleshooting()
