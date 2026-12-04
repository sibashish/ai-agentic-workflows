# Terraform + AWS Aurora PostgreSQL: Day-2 Operations & Lessons Learned

Reference runbook documenting 9 real-world Day-2 operational scenarios executed on `fde-pgvector-dev` (Aurora PostgreSQL 16.15 + `pgvector`), along with 10 production edge cases, AWS API limitations, and Terraform state recovery procedures uncovered during testing.

---

## Summary of Day-2 Labs Completed

| Lab | Scenario | Key Terraform / AWS Mechanism | Outcome & Takeaway |
| :--- | :--- | :--- | :--- |
| **Case 1** | Add Local Read Replica (`reader-1`) | `for_each = var.instances` + optional `availability_zone` | Added `reader-1` in `us-east-1b` without recreating existing nodes (when AZ matches). |
| **Case 2** | Read-Only Reader Endpoint & Custom Endpoint | `aws_rds_cluster.reader_endpoint` & `aws_rds_cluster_endpoint` | Verified `pg_is_in_recovery() = t` and write rejection (`read-only transaction`). |
| **Case 3** | Dynamic Parameter Change (No Reboot) | `apply_method = "immediate"` (`work_mem`, `statement_timeout`) | Applied live without restarting instances; new sessions picked up values immediately. |
| **Case 4** | Static Parameter Change (Reboot Required) | `apply_method = "pending-reboot"` (`shared_preload_libraries`) | Required explicit `aws rds reboot-db-instance` on both nodes before `pg_stat_statements` loaded. |
| **Case 5** | Cross-Region Read Replica / Global DB | `aws.west` provider alias + `aws_rds_global_cluster` | Discovered Aurora PostgreSQL requires Global Database (not `replication_source_identifier`) and customer-managed Secrets Manager passwords. |
| **Case 6** | Inaccessible S3 State Backend Recovery | `terraform state pull`, `-reconfigure`, `-migrate-state` | Tested S3 outage protection, failed over to local state backup, and migrated cleanly back to S3. |
| **Case 7** | Manual AZ Failover & Drift Check | `aws rds failover-db-cluster` + `terraform plan` | Confirmed runtime writer/reader swaps update DNS endpoints with `No changes` in Terraform state. |
| **Case 8** | Rolling Zero-Downtime Instance Scale-Up | Scale `reader-1` → failover → scale demoted `writer-1` | Upgraded `db.t4g.medium` → `db.t4g.large` with near-zero write downtime (< 30s DNS cutover). |
| **Case 9** | Blue/Green Deployment (Minor Upgrade) | `rds.logical_replication = 1` + `create-blue-green-deployment` | Confirmed `manage_master_user_password = true` blocks Blue/Green; documented customer-managed secret pattern + CLI workflow. |

---

## 10 Real-World Issues & Architectural Lessons Learned

### 1. `InvalidDBClusterStateFault` When Applying Changes to a Stopped Cluster
* **Symptom:** Running `terraform apply` to add instances or modify parameter groups fails with `InvalidDBClusterStateFault` while `fde-pgvector-dev` is `stopped`.
* **Root Cause:** `terraform plan` only reads metadata and succeeds on stopped clusters, whereas AWS requires the DB cluster to be `available` before mutating instances or configurations.
* **Fix:** Start the cluster and wait for `available` status before running `terraform apply`:
  ```bash
  aws rds start-db-cluster --db-cluster-identifier fde-pgvector-dev --region us-east-1
  aws rds wait db-cluster-available --db-cluster-identifier fde-pgvector-dev --region us-east-1
  ```

### 2. Unintended Instance Replacement (`-/+`) When Pinning `availability_zone`
* **Symptom:** Adding `availability_zone = "us-east-1a"` to `writer-1` caused Terraform to destroy and recreate `fde-pgvector-dev-writer-1` (`Forces replacement`).
* **Root Cause:** AWS had originally placed `writer-1` in a different AZ when `availability_zone` was omitted (`null`). Existing RDS/Aurora instances cannot move between AZs in place.
* **Fix:** Check an existing instance's current AZ via `aws rds describe-db-instances` before pinning it in HCL, or leave `availability_zone = null` so AWS manages placement without forcing replacement.

### 3. STS `ExpiredToken` Mid-Apply & Stale S3 `.tflock` (`PreconditionFailed` 412)
* **Symptom:** During long RDS operations (~11–12 minutes for instance replacement or resizing), temporary AWS STS credentials expired right before Terraform uploaded state to S3, writing `errored.tfstate` locally and leaving a stale S3 lock (`use_lockfile = true`).
* **Root Cause:** Default chained IAM `AssumeRole` sessions expire after 1 hour (or 15 minutes). Subsequent commands fail with `Error acquiring the state lock (StatusCode: 412)`.
* **Recovery Procedure:**
  ```bash
  awsrefresh
  terraform force-unlock -force <LOCK_ID>
  terraform state push errored.tfstate
  rm -f errored.tfstate
  terraform plan -var="assume_role_arn=\(TF_ROLE_ARN" -var="my_ip_cidr=\)MY_IP_CIDR"
  ```

### 4. Silent Skip of `.tf` Files With Trailing Spaces
* **Symptom:** `cross_region_replica.tf ` (with a trailing space copied from a document) was completely ignored by `terraform plan`, reporting `No changes` with zero syntax errors.
* **Root Cause:** Terraform strictly loads files ending in `.tf` (exact suffix match).
* **Fix:** Verify exact filenames with `ls -la` and strip trailing whitespace (`mv cross_region_replica.tf* cross_region_replica.tf`).

### 5. Aurora PostgreSQL Does Not Support Standalone Cross-Region Read Replicas
* **Symptom:** Creating an `aws_rds_cluster` in `us-west-2` with `replication_source_identifier` failed with `InvalidParameterCombination: The DB engine aurora-postgresql doesn't support cross-region read replicas`.
* **Root Cause:** Unlike Aurora MySQL, **Aurora PostgreSQL** only supports cross-region replication via **Aurora Global Database** (`aws_rds_global_cluster`), which replicates at the storage layer with sub-second RPO.

### 6. `manage_master_user_password = true` Blocks Aurora Global Database Conversion
* **Symptom:** Wrapping an existing cluster (`manage_master_user_password = true`) into `aws_rds_global_cluster` failed with `InvalidParameterValue: MasterUserPassword for the specified source DB cluster is managed by RDS`.
* **Fix:** For clusters that may join an Aurora Global Database, either create the cluster inside `global_cluster_identifier` from day one or manage the password via `random_password` + `aws_secretsmanager_secret` instead of `manage_master_user_password = true`.

### 7. `manage_master_user_password = true` Also Blocks RDS/Aurora Blue/Green Deployments
* **Symptom:** Calling `aws rds create-blue-green-deployment` failed with `SourceClusterNotSupportedFault: Databases using Secrets Manager are not currently supported for Blue Green Deployments`.
* **Production Best Practice:** Use customer-managed Secrets Manager secrets (`random_password` + `aws_secretsmanager_secret` + `aws_secretsmanager_secret_version`) passed into `master_password` in production Terraform modules. This preserves automated credential storage while keeping both **Blue/Green Deployments** and **Aurora Global Databases** unlocked.

### 8. Orphaned Aliased Provider Error (`Provider configuration not present`)
* **Symptom:** Deleting `cross_region_replica.tf` (which contained both `provider "aws" { alias = "west" }` and the `us-west-2` resources) blocked `terraform apply` from destroying the orphaned `us-west-2` resources.
* **Fix:** Remove aliased providers in two steps: keep the `provider "aws" { alias = "west" }` block while running `terraform apply` to destroy the resources, then delete the empty provider block afterward.

### 9. Cached Backend Metadata Mismatch During S3-to-Local State Failover
* **Symptom:** After commenting out `backend "s3"` in `main.tf` and copying `backup_before_case6.tfstate` to `terraform.tfstate`, `terraform plan` still failed with `Reason: Unsetting the previously set backend "s3"` even after `terraform init -reconfigure`.
* **Root Cause:** `.terraform/terraform.tfstate` still cached the previous S3 backend configuration descriptor.
* **Fix:** Remove `.terraform/terraform.tfstate` before reinitializing locally, and use `-migrate-state` when moving back to S3:
  ```bash
  rm -f .terraform/terraform.tfstate
  terraform init -reconfigure
  # ... verify plan ...
  # Uncomment backend "s3" in main.tf, then:
  terraform init -migrate-state -backend-config="bucket=\$TF_STATE_BUCKET"
  rm -f backup_before_case6.tfstate terraform.tfstate terraform.tfstate.backup
  ```

### 10. Runtime Writer/Reader Role Swaps vs. Static IaC State on Failover
* **Symptom:** Triggering a manual AZ failover (`aws rds failover-db-cluster`) promoted `reader-1` (`us-east-1b`) to Writer (`IsClusterWriter = True`), yet `terraform plan` reported `No changes`.
* **Root Cause:** Aurora tracks writer/reader roles dynamically at the control-plane level and updates cluster DNS CNAMEs (`endpoint` and `reader_endpoint`), while physical AZ placement remains unchanged.
* **Production Best Practices:**
  1. Use neutral map keys (`node-a`, `node-b` instead of `writer-1`, `reader-1`) so instance names never contradict their runtime role after a failover.
  2. Set `promotion_tier` (`0` for primary/standby pair, `15` for dedicated analytics replicas) to control failover priority deterministically.
  3. Always connect applications via the cluster **Writer Endpoint** (`endpoint`) and **Reader Endpoint** (`reader_endpoint`), never instance-specific endpoints.

---

## FinOps Verification Checklist
Before ending any lab session, verify all compute instances are `stopped` (or destroyed for secondary regions) so overnight charges remain `$0`:

```bash
for region in us-east-1 us-west-2; do
  echo "=== Region: \$region ==="
  aws rds describe-db-instances --region "\$region" \
    --query 'DBInstances[*].{ID:DBInstanceIdentifier,Cluster:DBClusterIdentifier,Size:DBInstanceClass,AZ:AvailabilityZone,Status:DBInstanceStatus}' \
    --output table
done
```

