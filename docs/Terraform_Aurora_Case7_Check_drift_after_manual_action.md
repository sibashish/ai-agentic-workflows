# Terraform\_Aurora\_Case7\_Check\_drift\_after\_manual\_action

Case 7: Manual AZ Failover & Terraform Drift Check

**1\. Verify Current Writer/Reader Roles & Endpoints**

 

```
cd ~/projects/ai-agentic-workflows/terraform/environments/dev
awsrefresh

 
export TF_STATE_BUCKET="sibashish-tfstate-094793112767-us-east-1"
export AWS_ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)
export TF_ROLE_ARN="arn:aws:iam::${AWS_ACCOUNT_ID}:role/TerraformDeployRole"
export MY_IP_CIDR="$(curl -s https://checkip.amazonaws.com | tr -d '[:space:]')/32"
echo $TF_STATE_BUCKET $AWS_ACCOUNT_ID $TF_ROLE_ARN $MY_IP_CIDR 

aws rds describe-db-clusters \
  --db-cluster-identifier fde-pgvector-dev \
  --region us-east-1 \
  --query 'DBClusters[0].DBClusterMembers[*].{Instance:DBInstanceIdentifier,IsWriter:IsClusterWriter}' \
  --output table
```

 

**2\. Trigger Manual AZ Failover (writer-1 → reader-1)**

Promote fde-pgvector-dev-reader-1 (us-east-1b) to become the new cluster writer:

 

```
aws rds failover-db-cluster \
  --db-cluster-identifier fde-pgvector-dev \
  --target-db-instance-identifier fde-pgvector-dev-reader-1 \
  --region us-east-1
```

 

Monitor the role swap (typically finishes in **30–60 seconds**):

 

```
% aws rds describe-db-clusters --db-cluster-identifier fde-pgvector-dev --region us-east-1 --query 'DBClusters[0].DBClusterMembers[*].{Instance:DBInstanceIdentifier,IsWriter:IsClusterWriter}' --output table

Output should be similar to below:
-------------------------------------------
|           DescribeDBClusters            |
+----------------------------+------------+
|          Instance          | IsWriter   |
+----------------------------+------------+
|  fde-pgvector-dev-reader-1 |  True      |
|  fde-pgvector-dev-writer-1 |  False     |
+----------------------------+------------+

```

 

**3\. Check Terraform State & Drift Behavior (terraform plan)**

Run terraform plan immediately after failover to see how Terraform reacts when AWS swaps writer/reader roles behind the scenes:

 

```
terraform plan -var="assume_role_arn=$TF_ROLE_ARN" -var="my_ip_cidr=$MY_IP_CIDR"
```

 

* **Expected Result (No changes):** Because your module uses for\_each \= var.instances (a map keyed by writer-1 and reader-1 rather than a count index) and Aurora tracks writer/reader roles dynamically at the cluster control-plane level, Terraform reports **No changes** and does **not** destroy or recreate either node\!  
* **Important Architecture Lesson:** Your cluster's **Writer Endpoint** (fde-pgvector-dev.cluster-...) automatically updates its DNS CNAME to point to fde-pgvector-dev-reader-1 (us-east-1b), while the **Reader Endpoint** (fde-pgvector-dev.cluster-ro-...) now points to fde-pgvector-dev-writer-1 (us-east-1a).  
* 

**4\. Optional: Fail Back to writer-1 (us-east-1a)**

If you want writer-1 back as the primary writer before Case 8:

bash

```
aws rds failover-db-cluster \
  --db-cluster-identifier fde-pgvector-dev \
  --target-db-instance-identifier fde-pgvector-dev-writer-1 \
  --region us-east-1
```

 


