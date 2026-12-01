# AWS Aurora PostgreSQL (`pgvector`) — FinOps & Lifecycle Management Guide

## 1. Cost Comparison by Cluster State (`us-east-1`)

| **Cluster State** | **Compute (`db.t4g.medium`)** | **Storage (~10 GB) + Secrets** | **Estimated Cost** | **When to Use** |
| :--- | :--- | :--- | :--- | :--- |
| **Running (24/7)** | ~$0.073 / hr (~$53.29 / mo) | ~$1.40 – $2.40 / mo | **~$55 – $57 / month** (~$1.85 / day) | Active cloud testing, demos, or benchmarking. |
| **Stopped (Paused)** | **$0.00 / hr** | ~$1.40 – $2.40 / mo | **~$1.40 – $2.50 / month** (~$0.06 / day) | Pausing overnight or for a few days while preserving tables and vectors. |
| **Destroyed (`terraform destroy`)** | **$0.00 / hr** | **$0.00 / mo** (<$0.01 S3 state) | **~$0.00 / month** | Idle periods >1 week while developing locally against `--db-target docker`. |

---

## 2. Best Practices to Keep Your AWS Bill Near $0

* **Default to Local Docker (`--db-target docker`) for Daily Coding:** Build and test prompts, chunking, and schema changes locally at **$0.00/hr**, and spin up or start Aurora only when validating cloud TLS, Secrets Manager, or Terraform deployments.
* **Stop Aurora Immediately After Testing:** Pausing compute cuts ~96% of hourly charges immediately while keeping all your `pgvector` tables and HNSW indexes intact.
* **Watch the 7-Day Auto-Restart Rule:** AWS automatically restarts any stopped Aurora cluster after **7 consecutive days** to apply maintenance patches. If you won't use Aurora for more than a week, run `terraform destroy` instead of leaving it stopped.
* **Set an AWS Billing Alert ($5 / $10 Threshold):** Configure a zero-spend or $10 monthly budget alert in **AWS Billing and Cost Management → Budgets** so you receive an email if a cluster ever auto-restarts unnoticed.

---

## 3. Refresh Expired AWS CLI Credentials (Run First)
Browser-based `aws login` tokens expire after ~1 hour. Run these three commands before running any `aws rds` or `terraform` commands:

```bash
unset AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY AWS_SESSION_TOKEN AWS_CREDENTIAL_EXPIRATION
aws login
eval "\$(aws configure export-credentials --format env)"
```

---

## 4. Option A: Stop & Start the Cluster (Preserves All Data & Endpoint)
Use this when you want to pause hourly compute charges (`$0.073/hr` → `$0.00/hr`) without deleting your tables, vectors, or `.env` configuration.

### Stop the Cluster
```bash
aws rds stop-db-cluster --db-cluster-identifier fde-pgvector-dev

# Verify status transitions to 'stopping' -> 'stopped'
aws rds describe-db-clusters --db-cluster-identifier fde-pgvector-dev \
  --query "DBClusters.[DBClusterIdentifier,Status]" --output table
```

### Start the Cluster Back Up (~2–3 Minutes)
*(Your `writer_endpoint` and `master_secret_arn` stay identical—no `.env` changes required unless your laptop's public IP changed.)*

```bash
aws rds start-db-cluster --db-cluster-identifier fde-pgvector-dev

# Wait until Status returns 'available'
aws rds describe-db-clusters --db-cluster-identifier fde-pgvector-dev \
  --query "DBClusters.[DBClusterIdentifier,Status,Endpoint]" --output table
```

---

## 5. Option B: Completely Remove the Cluster (`terraform destroy` → $0/Month)
Use this when you are finished testing in AWS and want **$0.00/month** ongoing charges. Because your cluster is managed via Terraform, you can recreate it cleanly in ~8 minutes anytime.

### Step 1: Destroy All Aurora Resources via Terraform
```bash
cd /Users/sibashish/projects/ai-agentic-workflows/terraform/environments/dev

export ACCOUNT_ID="<YOUR_ACCOUNT_ID>"
export MY_IP_CIDR="\$(curl -4 -s https://amazonaws.com)/32"

terraform destroy -auto-approve \
  -var="assume_role_arn=arn:aws:iam::\${ACCOUNT_ID}:role/TerraformDeployRole" \
  -var="my_ip_cidr=\${MY_IP_CIDR}"
```
*(Note: Keep your S3 remote state bucket `sibashish-tfstate-<YOUR_ACCOUNT_ID>-us-east-1` and `TerraformDeployRole` intact—they cost `<$0.01/month` and let you redeploy instantly later.)*

### Step 2: Verify Zero Active DB Clusters Remain
```bash
aws rds describe-db-clusters --query "DBClusters[*].[DBClusterIdentifier,Status]" --output table
```

### Step 3: How to Recreate the Cluster Later (~8 Minutes)
Whenever you want Aurora back:
1. Run `terraform apply` inside `terraform/environments/dev` with a fresh `MY_IP_CIDR`.
2. Update `AURORA_DB_HOST` and `AURORA_SECRET_ARN` in your local `.env` with the new Terraform outputs.
3. Run `DB_TARGET=aurora python3 vectordb_rag_troubleshooting.py` to automatically re-initialize `pgvector` and re-ingest your runbooks.

