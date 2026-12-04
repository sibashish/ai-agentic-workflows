# Terraform Aurora Day-2 Lab — Case 3: Dynamic Parameter Change (No Restart)

Objective: Modify dynamic PostgreSQL cluster parameters (work\_mem and statement\_timeout) using apply\_method \= "immediate" and confirm changes take effect immediately without rebooting writer-1 or reader-1.

# **1\. Pre-Flight Exports**

cd terraform/environments/dev  
awsrefresh

export AWS\_ACCOUNT\_ID=\$(aws sts get-caller-identity \--query Account \--output text)  
export TF\_ROLE\_ARN="arn:aws:iam::\${AWS\_ACCOUNT\_ID}:role/TerraformDeployRole"  
export MY\_IP\_CIDR="\$(curl \-s https\://checkip.amazonaws.com \| tr \-d '\[:space:\]')/32"

# **2\. Update terraform/environments/dev/main.tf**

Update cluster\_parameters inside module "aurora\_pgvector":

  cluster\_parameters \= \[  
    { name \= "rds.force\_ssl", value \= "1", apply\_method \= "immediate" },  
    { name \= "work\_mem", value \= "131072", apply\_method \= "immediate" },      \# 128 MB  
    { name \= "statement\_timeout", value \= "30000", apply\_method \= "immediate" } \# 30s  
  \]

# **3\. Apply & Verify Parameter Group Sync Status**

terraform plan \-var="assume\_role\_arn=\$TF\_ROLE\_ARN" \-var="my\_ip\_cidr=\$MY\_IP\_CIDR"  
terraform apply \-var="assume\_role\_arn=\$TF\_ROLE\_ARN" \-var="my\_ip\_cidr=\$MY\_IP\_CIDR"

\# Verify ParamStatus is 'in-sync' (no 'pending-reboot' required)  
aws rds describe-db-clusters \--db-cluster-identifier fde-pgvector-dev \\  
  \--query 'DBClusters\[0\].DBClusterMembers\[\*\].{Instance:DBInstanceIdentifier,ParamStatus:DBClusterParameterGroupStatus}' \\  
  \--output table

# **4\. Verify Live Settings in psql (New Session)**

Note: Existing open psql sessions retain prior session defaults; open a fresh connection to verify:

export WRITER\_EP=\$(terraform output \-raw writer\_endpoint)  
export SECRET\_ARN=\$(terraform output \-raw master\_secret\_arn)  
export PGPASSWORD=\$(aws secretsmanager get-secret-value \--secret-id "\$SECRET\_ARN" \\  
  \--query 'SecretString' \--output text \| python3 \-c "import sys, json; print(json.load(sys.stdin)\['password'\])")

PGSSLMODE=verify-full PGSSLROOTCERT=../../../certs/global-bundle.pem \\  
  psql \-h "\$WRITER\_EP" \-p 5432 \-U dba\_admin \-d consensus\_db \-c "SHOW work\_mem; SHOW statement\_timeout;"

# **Expected Result**

• DBClusterParameterGroupStatus returns 'in-sync' immediately on both writer-1 and reader-1.  
• psql outputs work\_mem \= 128MB and statement\_timeout \= 30s with zero instance downtime.