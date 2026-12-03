import time
from helper.pinecone_vectordb_helper import (
    batch_upsert_pinecone_objects,
    configure_pinecone_index,
    create_pinecone_index,
    delete_pinecone_objects,
    describe_pinecone_index,
    drop_pinecone_index,
    drop_pinecone_namespace,
    fetch_pinecone_objects,
    get_pinecone_index_stats,
    list_pinecone_indexes,
    search_pinecone_objects,
    store_pinecone_object,
    update_pinecone_metadata,
)

DEMO_INDEX = "dbre-demo-sandbox"
DEMO_NAMESPACE = "demo_runbooks"


def main() -> None:
    print("1. Creating & inspecting Pinecone Serverless index...")
    create_pinecone_index(index_name=DEMO_INDEX, dimension=768, metric="cosine")
    print("   Active indexes:", list_pinecone_indexes())
    print("   Index details :", describe_pinecone_index(DEMO_INDEX))

    print("\n2. Upserting single record + batch records into namespace...")
    store_pinecone_object(
        title="PostgreSQL Missing Relation Does Not Exist",
        content="Check current_database(), search_path, and recent Flyway DDL migrations.",
        category="postgres",
        metadata={"jira_ref": "DBRE-184", "severity": 2},
        table_name=DEMO_NAMESPACE,
        index_name=DEMO_INDEX,
    )
    batch_upsert_pinecone_objects(
        records=[
            {
                "title": "PostgreSQL Deadlock Detected During Concurrent Updates",
                "content": "Enforce consistent primary-key lock order across worker threads.",
                "category": "postgres",
                "metadata": {"jira_ref": "DBRE-192", "severity": 2},
            },
            {
                "title": "Aurora MySQL High CPU & InnoDB Lock Contention",
                "content": "Inspect performance_schema.data_lock_waits for unindexed UPDATEs.",
                "category": "aurora-mysql",
                "metadata": {"jira_ref": "DBRE-104", "severity": 1},
            },
        ],
        table_name=DEMO_NAMESPACE,
        index_name=DEMO_INDEX,
    )

    time.sleep(2)
    print("   Index stats after upsert:", get_pinecone_index_stats(DEMO_INDEX))

    print("\n3. Fetching record by primary key ID ('DBRE-184')...")
    fetched = fetch_pinecone_objects(ids=["DBRE-184"], table_name=DEMO_NAMESPACE, index_name=DEMO_INDEX)
    print("   Fetched title:", fetched.get("DBRE-184", {}).get("title"))

    print("\n4. Updating schemaless metadata (adding 'owner' & bumping 'severity')...")
    update_pinecone_metadata(
        record_id="DBRE-184",
        set_metadata={"owner": "Core-DBRE", "severity": 1},
        table_name=DEMO_NAMESPACE,
        index_name=DEMO_INDEX,
    )
    time.sleep(1)
    updated = fetch_pinecone_objects(ids=["DBRE-184"], table_name=DEMO_NAMESPACE, index_name=DEMO_INDEX)
    print("   Updated metadata:", updated.get("DBRE-184", {}).get("flat_metadata"))

    print("\n5. Running cosine similarity search with metadata filter (category='postgres')...")
    hits = search_pinecone_objects(
        query_text="relation tabular_99 does not exist error",
        search_type="dense",
        top_k=2,
        category_filter="postgres",
        table_name=DEMO_NAMESPACE,
        index_name=DEMO_INDEX,
    )
    for h in hits:
        print(f"   -> Match {h['id']} | Score: {h['score']} | Title: {h['title']}")

    print("\n6. Deleting single record ('DBRE-104') and clearing namespace...")
    delete_pinecone_objects(ids=["DBRE-104"], table_name=DEMO_NAMESPACE, index_name=DEMO_INDEX)
    drop_pinecone_namespace(table_name=DEMO_NAMESPACE, index_name=DEMO_INDEX)
    time.sleep(1)
    print("   Stats after namespace clear:", get_pinecone_index_stats(DEMO_INDEX))

    print("\n7. Toggling deletion protection & dropping temporary demo index...")
    configure_pinecone_index(index_name=DEMO_INDEX, deletion_protection="disabled")
    drop_pinecone_index(index_name=DEMO_INDEX)
    print("   Remaining indexes:", list_pinecone_indexes())


if __name__ == "__main__":
    main()
