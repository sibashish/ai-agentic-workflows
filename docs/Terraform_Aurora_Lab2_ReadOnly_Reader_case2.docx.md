# **Terraform Aurora Day-2 Lab 2: Read-Only Reader Endpoint & Custom Reader Access**

Objective: Expose the Aurora cluster's built-in Read-Only Reader Endpoint in Terraform outputs, create a dedicated Custom Reader Endpoint (optional), and verify read-only routing and write-rejection behavior via psql.

## **1\. How Aurora Read-Only Endpoints Work**

* **Built-in Cluster Reader Endpoint (.cluster-ro-...):** Automatically load-balances read connections across all available Aurora Replicas (reader-1). If no replicas exist, it falls back to the writer node.  
* **Custom Endpoint (Optional):** Lets you group a specific subset of replicas (e.g., analytics-only nodes) behind a dedicated DNS endpoint so heavy reporting or RAG batch jobs don't impact primary replicas.  
* **Storage-Level Read Consistency:** Because Aurora shares a single distributed storage volume across AZs, reader-1 sees committed pgvector writes within \~10–20 ms without WAL shipping lag.

## **2\. Expose Reader Endpoint in Terraform Outputs**

Your module (terraform/modules/aurora-pgvector/outputs.tf) already defines reader\_endpoint, but terraform/environments/dev/main.tf currently only outputs writer\_endpoint and master\_secret\_arn. Add reader\_endpoint (and an optional custom analytics endpoint) to terraform/environments/dev/main.tf:

\# Add to terraform/environments/dev/main.tf (alongside existing outputs)  
output "reader\_endpoint" {  
  value \= module.aurora\_pgvector.reader\_endpoint  
}

\# Optional: Dedicated Custom Endpoint targeting only reader-1  
resource "aws\_rds\_cluster\_endpoint" "analytics\_reader" {  
  cluster\_identifier          \= "fde-pgvector-dev"  
  cluster\_endpoint\_identifier \= "fde-pgvector-dev-analytics"  
  custom\_endpoint\_type        \= "READER"  
  static\_members              \= \["fde-pgvector-dev-reader-1"\]

  depends\_on \= \[module.aurora\_pgvector\]  
}

output "custom\_reader\_endpoint" {  
  value \= aws\_rds\_cluster\_endpoint.analytics\_reader.endpoint  
}

## **3\. Apply & Export Credentials**

cd terraform/environments/dev  
awsrefresh

export AWS\_ACCOUNT\_ID=\$(aws sts get-caller-identity \--query Account \--output text)  
export TF\_ROLE\_ARN="arn:aws:iam::\${AWS\_ACCOUNT\_ID}:role/TerraformDeployRole"  
export MY\_IP\_CIDR="\$(curl \-s https\://checkip.amazonaws.com \| tr \-d '\[:space:\]')/32"

terraform apply \-var="assume\_role\_arn=\$TF\_ROLE\_ARN" \-var="my\_ip\_cidr=\$MY\_IP\_CIDR"

export WRITER\_EP=\$(terraform output \-raw writer\_endpoint)  
export READER\_EP=\$(terraform output \-raw reader\_endpoint)  
export SECRET\_ARN=\$(terraform output \-raw master\_secret\_arn)  
export PGPASSWORD=\$(aws secretsmanager get-secret-value \\  
  \--secret-id "\$SECRET\_ARN" \\  
  \--query 'SecretString' \\  
  \--output text \| python3 \-c "import sys, json; print(json.load(sys.stdin)\['password'\])")

echo "Writer Endpoint : \$WRITER\_EP"  
echo "Reader Endpoint : \$READER\_EP" 

## **4\. Verify Read-Only Routing & Write Protection via psql**

Connect to the Reader Endpoint using verify-full TLS and confirm you land on reader-1 in read-only recovery mode:

PGSSLMODE=verify-full PGSSLROOTCERT=../../../certs/global-bundle.pem \\  
  psql \-h "\$READER\_EP" \-p 5432 \-U dba\_admin \-d consensus\_db

\-- Inside psql:  
SELECT pg\_is\_in\_recovery() AS is\_reader, inet\_server\_addr() AS node\_ip;  
\-- Expected: is\_reader \= t

\-- Test write rejection on the reader endpoint:  
CREATE TABLE test\_ro\_check (id int);  
\-- Expected error: ERROR: cannot execute CREATE TABLE in a read-only transaction

## **5\. Cleanup Custom Endpoint (Optional Before Next Lab)**

Keep reader-1 running for Labs 3, 4, and 7\. If you added aws\_rds\_cluster\_endpoint.analytics\_reader, you can remove just that resource block whenever you want to return to standard cluster endpoints.