# **Terraform Aurora Day-2 Ops — Use Case 1: Local Read Replica & AZ Pinning**

Target Environment: terraform/environments/dev \| Cluster: fde-pgvector-dev

## **1\. Pre-Flight: Start Cluster & Export Required Variables**

Aurora clusters must be in the AVAILABLE state before Terraform can provision or modify cluster instances. Start the cluster, wait for readiness, and export TF\_ROLE\_ARN and MY\_IP\_CIDR dynamically:

./scripts/aurora.sh start && ./scripts/aurora.sh wait

export AWS\_ACCOUNT\_ID=\$(aws sts get-caller-identity \--query Account \--output text)  
export TF\_ROLE\_ARN="arn:aws:iam::\${AWS\_ACCOUNT\_ID}:role/TerraformDeployRole"  
export MY\_IP\_CIDR="\$(curl \-s https\://checkip.amazonaws.com \| tr \-d '\[:space:\]')/32"

echo "Role ARN : \$TF\_ROLE\_ARN"  
echo "My IP    : \$MY\_IP\_CIDR"

## **2\. Update Module Schema for Optional Availability Zone Pinning**

Update terraform/modules/aurora-pgvector/variables.tf and terraform/modules/aurora-pgvector/main.tf to accept an optional availability\_zone parameter per instance:

\# terraform/modules/aurora-pgvector/variables.tf  
variable "instances" {  
  description \= "Map of named Aurora instances (prevents count-reordering failover bugs)"  
  type \= map(object({  
    instance\_class      \= string  
    publicly\_accessible \= bool  
    availability\_zone   \= optional(string)  
  }))  
}

\# terraform/modules/aurora-pgvector/main.tf  
resource "aws\_rds\_cluster\_instance" "nodes" {  
  for\_each            \= var.instances  
  identifier          \= "fde-pgvector-\${var.environment}-\${each.key}"  
  cluster\_identifier  \= aws\_rds\_cluster.this.id  
  instance\_class      \= each.value.instance\_class  
  engine              \= aws\_rds\_cluster.this.engine  
  engine\_version      \= aws\_rds\_cluster.this.engine\_version  
  publicly\_accessible \= each.value.publicly\_accessible  
  availability\_zone   \= each.value.availability\_zone  
  apply\_immediately   \= var.environment \== "dev" ? true : false

  lifecycle {  
    ignore\_changes \= \[engine\_version\]  
  }  
}

## **3\. Configure Local Replica in terraform/environments/dev/main.tf**

Add reader-1 in us-east-1b alongside writer-1 in us-east-1a. Both inherit the cluster VPC and fde-pgvector-dev-subnets DB subnet group automatically:

  instances \= {  
    writer-1 \= {  
      instance\_class      \= "db.t4g.medium"  
      publicly\_accessible \= true  
      availability\_zone   \= "us-east-1a"  
    }  
    reader-1 \= {  
      instance\_class      \= "db.t4g.medium"  
      publicly\_accessible \= true  
      availability\_zone   \= "us-east-1b"  
    }  
  }

## **4\. Execute Plan, Apply & Verify Multi-AZ Roles**

cd terraform/environments/dev  
terraform plan \-var="assume\_role\_arn=\$TF\_ROLE\_ARN" \-var="my\_ip\_cidr=\$MY\_IP\_CIDR"  
terraform apply \-var="assume\_role\_arn=\$TF\_ROLE\_ARN" \-var="my\_ip\_cidr=\$MY\_IP\_CIDR"

\# Verify writer/reader roles and Availability Zone placement  
aws rds describe-db-clusters \--db-cluster-identifier fde-pgvector-dev \\  
  \--query 'DBClusters\[0\].DBClusterMembers\[\*\].{Instance:DBInstanceIdentifier,IsWriter:IsClusterWriter}' \--output table

aws rds describe-db-instances \\  
  \--query 'DBInstances\[?DBClusterIdentifier==\`fde-pgvector-dev\`\].{ID:DBInstanceIdentifier,AZ:AvailabilityZone,Status:DBInstanceStatus}' \--output table

## **5\. Verify Read-Only Recovery State in PostgreSQL**

Connect to reader-1 (or the cluster reader endpoint) via psql and confirm pg\_is\_in\_recovery() returns t (true):

51\. Fetch the endpoints and password 

export WRITER\_EP=\$(terraform output \-raw writer\_endpoint)

export SECRET\_ARN=\$(terraform output \-raw master\_secret\_arn)

export PGPASSWORD=\$(aws secretsmanager get-secret-value \\

  \--secret-id "\$SECRET\_ARN" \\

  \--query 'SecretString' \\

  \--output text \| python3 \-c "import sys, json; print(json.load(sys.stdin)\['password'\])")

\# Optional: fetch the cluster Reader Endpoint (automatically balances read traffic to reader-1)

export READER\_EP=\$(aws rds describe-db-clusters \\

  \--db-cluster-identifier fde-pgvector-dev \\

  \--query 'DBClusters\[0\].ReaderEndpoint' \\

  \--output text)

echo "Writer Endpoint : \$WRITER\_EP"

echo "Reader Endpoint : \$READER\_EP"

5.2 Connect to the writer endpoint

PGSSLMODE=verify-full PGSSLROOTCERT=../../../certs/global-bundle.pem \\

  psql \-h "\$WRITER\_EP" \-p 5432 \-U dba\_admin \-d consensus\_db

5.3 Connect to the reader endpoint 

PGSSLMODE=verify-full PGSSLROOTCERT=../../../certs/global-bundle.pem \\

  psql \-h "\$READER\_EP" \-p 5432 \-U dba\_admin \-d consensus\_db

Run the following on both 

SELECT pg\_is\_in\_recovery(), inet\_server\_addr();

The output should be like below with different ip address

consensus\_db=\> SELECT pg\_is\_in\_recovery(), inet\_server\_addr();

 pg\_is\_in\_recovery \| inet\_server\_addr

\-------------------+------------------

 t                 \| 172.31.12.157

(1 row)

# **Error while running apply**

Sometime we may face issue like 

module.aurora\_pgvector.aws\_rds\_cluster\_instance.nodes\["writer-1"\]: Still creating... \[05m40s elapsed\]

module.aurora\_pgvector.aws\_rds\_cluster\_instance.nodes\["writer-1"\]: Creation complete after 5m40s \[id=fde-pgvector-dev-writer-1\]

╷

│ Error: failed to upload state: operation error S3: PutObject, https response error StatusCode: 400, RequestID: HP5RCEZ7DABSR20S, HostID: JSgxMkr/aAMnxPzuwzeHY2KoTvNOhdk0M1lh/TdHXw/S9n2TGQcZzTvlH1JcwnAz/7vQW+ijZRg=, api error ExpiredToken: The provided token has expired.

│

│

╵

╷

│ Error: Failed to save state

│

│ Error saving state: failed to upload state: operation error S3: PutObject, https response error StatusCode: 400, RequestID: HP5GVZZD75008FY2, HostID:

│ T1v+Yaf/z8ohXd5yI4cActFyIN4mUjJUxVmjohCaEQ/4a8ypOejMTbHa0btZDmCA/mruqIjOBZw=, api error ExpiredToken: The provided token has expired.

╵

╷

│ Error: Failed to persist state to backend

│

│ The error shown above has prevented Terraform from writing the updated state to the configured backend. To allow for recovery, the state has been written to the file "errored.tfstate"

│ in the current working directory.

│

│ Running "terraform apply" again at this point will create a forked state, making it harder to recover.

│

│ To retry writing this state, use the following command:

│     terraform state push errored.tfstate

│

╵

╷

│ Error: Error releasing the state lock

│

│ Error message: unable to retrieve file from S3 bucket 'sibashish-tfstate-<account-id>-us-east-1' with key 'aurora-pgvector/dev/terraform.tfstate.tflock': operation error S3:

│ GetObject, https response error StatusCode: 400, RequestID: HP5P7NS95KE2BGJQ, HostID: /RVsrIJLfNApoRKk5E1SR1aLTGLbQEdPyWvlpOE3gP8/GZCWzsdlHs8yXP/6Q7lvyR9jCUYAHAw=, api error

│ ExpiredToken: The provided token has expired.

│

│ Terraform acquires a lock when accessing your state to prevent others

│ running Terraform to potentially modify the state at the same time. An

│ error occurred while releasing this lock. This could mean that the lock

│ did or did not release properly. If the lock didn't release properly,

│ Terraform may not be able to run future commands since it'll appear as if

│ the lock is held.

│

│ In this scenario, please call the "force-unlock" command to unlock the

│ state manually. This is a very dangerous operation since if it is done

│ erroneously it could result in two people modifying state at the same time.

│ Only call this command if you're certain that the unlock above failed and

│ that no one else is holding a lock.

╵

Here it is because the credentials expired. Then perform the below steps

awsrefresh

terraform state push errored.tfstate

If it complains as below

│ Error: Error acquiring the state lock

│

│ Error message: operation error S3: PutObject, https response error StatusCode: 412, RequestID: GR88186CQF39SAQF, HostID:

Then run the following 

 

\# 1\. Force-unlock using the exact ID from your output

terraform force-unlock \-force 24365df6-e938-fc5f-68b3-3a53bda0fe35

\# 2\. Push your saved local state snapshot to S3

terraform state push errored.tfstate

\# 3\. Clean up the local recovery file and verify zero drift

rm \-f errored.tfstate

terraform plan \-var="assume\_role\_arn=\$TF\_ROLE\_ARN" \-var="my\_ip\_cidr=\$MY\_IP\_CIDR"

should result in 

No changes. Your infrastructure matches the configuration.

