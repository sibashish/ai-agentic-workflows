import json
import os
import sys
import boto3
import psycopg


def main() -> None:
    secret_arn = os.getenv("AURORA_SECRET_ARN")
    host = os.getenv("AURORA_DB_HOST")
    dbname = os.getenv("AURORA_DB_NAME", "consensus_db")
    user = os.getenv("AURORA_DB_USER", "dba_admin")
    region = os.getenv("AWS_REGION", "us-east-1")

    if not secret_arn or not host:
        print("DBRE Toolbox ready. Set AURORA_SECRET_ARN and AURORA_DB_HOST to test live Aurora connectivity.")
        sys.exit(0)

    sm = boto3.client("secretsmanager", region_name=region)
    secret = json.loads(sm.get_secret_value(SecretId=secret_arn)["SecretString"])

    with psycopg.connect(
        host=host,
        port=int(os.getenv("AURORA_DB_PORT", "5432")),
        dbname=dbname,
        user=user,
        password=secret["password"],
        sslmode="verify-full",
        sslrootcert="/etc/ssl/certs/rds-global-bundle.pem",
    ) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT version(), current_database(), ssl, version AS tls_version FROM pg_stat_ssl WHERE pid = pg_backend_pid();")
            print("Connected to Aurora:", cur.fetchone())


if __name__ == "__main__":
    main()
