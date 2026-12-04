# **Case 4: Static Parameter Change (Reboot Required)**

This lab modifies a static Aurora PostgreSQL cluster parameter (shared\_preload\_libraries \= 'pg\_stat\_statements') using apply\_method \= 'pending-reboot', observes the pending-reboot state across cluster members, and reboots the instances so the extension can be loaded.

## **1\. Pre-Flight Exports**

cd terraform/environments/dev  
awsrefresh

export AWS\_ACCOUNT\_ID=\$(aws sts get-caller-identity \--query Account \--output text)  
export TF\_ROLE\_ARN="arn:aws:iam::\${AWS\_ACCOUNT\_ID}:role/TerraformDeployRole"  
export MY\_IP\_CIDR="\$(curl \-s https\://checkip.amazonaws.com \| tr \-d '\[:space:\]')/32"

## **2\. Update terraform/environments/dev/main.tf**

Add shared\_preload\_libraries with apply\_method \= "pending-reboot" (setting "immediate" on a static parameter fails at the AWS RDS API):

  cluster\_parameters \= \[  
    { name \= "rds.force\_ssl", value \= "1", apply\_method \= "immediate" },  
    { name \= "work\_mem", value \= "131072", apply\_method \= "immediate" },  
    { name \= "statement\_timeout", value \= "30000", apply\_method \= "immediate" },  
    { name \= "shared\_preload\_libraries", value \= "pg\_stat\_statements", apply\_method \= "pending-reboot" }  
  \]

## **3\. Apply & Inspect pending-reboot Status**

terraform apply \-var="assume\_role\_arn=\$TF\_ROLE\_ARN" \-var="my\_ip\_cidr=\$MY\_IP\_CIDR"

aws rds describe-db-clusters \--db-cluster-identifier fde-pgvector-dev \\  
  \--query 'DBClusters\[0\].DBClusterMembers\[\*\].{Instance:DBInstanceIdentifier,ParamStatus:DBClusterParameterGroupStatus}' \\  
  \--output table

## **4\. Reboot Both Instances & Enable pg\_stat\_statements**

Aurora does not automatically reboot instances for pending-reboot parameters. Reboot both writer-1 and reader-1:

aws rds reboot-db-instance \--db-instance-identifier fde-pgvector-dev-writer-1  
aws rds reboot-db-instance \--db-instance-identifier fde-pgvector-dev-reader-1  
aws rds wait db-instance-available \--db-instance-identifier fde-pgvector-dev-writer-1  
aws rds wait db-instance-available \--db-instance-identifier fde-pgvector-dev-reader-1

## **5\. Verify via psql**

export WRITER\_EP=\$(terraform output \-raw writer\_endpoint)  
export SECRET\_ARN=\$(terraform output \-raw master\_secret\_arn)  
export PGPASSWORD=\$(aws secretsmanager get-secret-value \--secret-id "\$SECRET\_ARN" \\  
  \--query 'SecretString' \--output text \| python3 \-c "import sys, json; print(json.load(sys.stdin)\['password'\])")

PGSSLMODE=verify-full PGSSLROOTCERT=../../../certs/global-bundle.pem \\  
  psql \-h "\$WRITER\_EP" \-p 5432 \-U dba\_admin \-d consensus\_db \\  
  \-c "SHOW shared\_preload\_libraries; CREATE EXTENSION IF NOT EXISTS pg\_stat\_statements;"