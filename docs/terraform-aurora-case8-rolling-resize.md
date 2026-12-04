# Case 8: Rolling Zero-Downtime Instance Class Scale-Up

## Production Zero-Downtime Pattern
Resizing an active Aurora writer directly causes **5 to 10 minutes of write downtime** while AWS stops and modifies the compute node. To achieve **near-zero downtime (< 15 seconds of DNS failover blip)**:

1. **Resize the Reader First:** Scale the read replica (`reader-1`) to the larger `instance_class` while `writer-1` keeps serving production writes uninterrupted.
2. **Fail Over to the Upgraded Reader:** Run `aws rds failover-db-cluster` to promote the larger reader to Writer (~15-30 seconds DNS cutover).
3. **Resize the Demoted Old Writer:** Scale the demoted node (`writer-1`) to match the larger `instance_class` while it acts as a reader.

---

## Step 1: Pre-Flight Exports & Check Current Writer
```bash
cd ~/projects/ai-agentic-workflows/terraform/environments/dev
awsrefresh

export AWS_ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)
export TF_ROLE_ARN="arn:aws:iam::${AWS_ACCOUNT_ID}:role/TerraformDeployRole"
export MY_IP_CIDR="$(curl -s https://checkip.amazonaws.com | tr -d '[:space:]')/32"
echo $TF_STATE_BUCKET $AWS_ACCOUNT_ID $TF_ROLE_ARN $MY_IP_CIDR

aws rds describe-db-clusters --db-cluster-identifier fde-pgvector-dev --region us-east-1 \
  --query 'DBClusters[0].DBClusterMembers[*].{Instance:DBInstanceIdentifier,IsWriter:IsClusterWriter}' --output table

aws rds describe-db-instances --region us-east-1 \
  --query 'DBInstances[?DBClusterIdentifier==`fde-pgvector-dev`].{Instance:DBInstanceIdentifier,Size:DBInstanceClass,AZ:AvailabilityZone,Status:DBInstanceStatus}' --output table

```
It will show something like below
```bash
-------------------------------------------
|           DescribeDBClusters            |
+----------------------------+------------+
|          Instance          | IsWriter   |
+----------------------------+------------+
|  fde-pgvector-dev-reader-1 |  False     |
|  fde-pgvector-dev-writer-1 |  True      |
+----------------------------+------------+

---------------------------------------------------------------------------
|                           DescribeDBInstances                           |
+------------+-----------------------------+----------------+-------------+
|     AZ     |          Instance           |     Size       |   Status    |
+------------+-----------------------------+----------------+-------------+
|  us-east-1b|  fde-pgvector-dev-reader-1  |  db.t4g.large  |  available  |
|  us-east-1a|  fde-pgvector-dev-writer-1  |  db.t4g.medium |  available  |
+------------+-----------------------------+----------------+-------------+
```
---

## Step 2: Pass 1 — Scale `reader-1` to `db.t4g.large`
Update `terraform/environments/dev/main.tf` so `reader-1` uses `db.t4g.large` while `writer-1` stays `db.t4g.medium`:

```hcl
  instances = {
    writer-1 = {
      instance_class      = "db.t4g.medium"
      publicly_accessible = true
      availability_zone   = "us-east-1a"
    }
    reader-1 = {
      instance_class      = "db.t4g.large"
      publicly_accessible = true
      availability_zone   = "us-east-1b"
    }
  }
```

Apply Pass 1 (in-place modification; does not destroy `reader-1`):

```bash
terraform plan -var="assume_role_arn=${TF_ROLE_ARN}" -var="my_ip_cidr=${MY_IP_CIDR}"
terraform apply -var="assume_role_arn=${TF_ROLE_ARN}" -var="my_ip_cidr=${MY_IP_CIDR}"
```

---

## Step 3: Fail Over Traffic to the Upgraded `db.t4g.large` Node
Once `reader-1` is `available` on `db.t4g.large`, promote it to Writer:

```bash
aws rds failover-db-cluster \
  --db-cluster-identifier fde-pgvector-dev \
  --target-db-instance-identifier fde-pgvector-dev-reader-1 \
  --region us-east-1

aws rds describe-db-clusters --db-cluster-identifier fde-pgvector-dev --region us-east-1 \
  --query 'DBClusters[0].DBClusterMembers[*].{Instance:DBInstanceIdentifier,IsWriter:IsClusterWriter}' --output table
```

---

## Step 4: Pass 2 — Scale Demoted `writer-1` to `db.t4g.large` (Then Scale Back for FinOps)
Update `terraform/environments/dev/main.tf` so both nodes use `db.t4g.large`:

```hcl
  instances = {
    writer-1 = {
      instance_class      = "db.t4g.large"
      publicly_accessible = true
      availability_zone   = "us-east-1a"
    }
    reader-1 = {
      instance_class      = "db.t4g.large"
      publicly_accessible = true
      availability_zone   = "us-east-1b"
    }
  }
```

```bash
terraform plan -var="assume_role_arn=${TF_ROLE_ARN}" -var="my_ip_cidr=${MY_IP_CIDR}"
terraform apply -var="assume_role_arn=${TF_ROLE_ARN}" -var="my_ip_cidr=${MY_IP_CIDR}"
```

### FinOps Scale-Down After Verification
Revert both `instance_class` values back to `"db.t4g.medium"` in `main.tf` and run `terraform apply` 

