# Case 6 (Inaccessible S3 State Backend Simulation & Recovery)

1\. Snapshot Current S3 State

bash

```
cd ~/projects/ai-agentic-workflows/terraform/environments/dev
awsrefresh

export TF_STATE_BUCKET="sibashish-tfstate-094793112767-us-east-1"
export AWS_ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)
export TF_ROLE_ARN="arn:aws:iam::${AWS_ACCOUNT_ID}:role/TerraformDeployRole"
export MY_IP_CIDR="$(curl -s https://checkip.amazonaws.com | tr -d '[:space:]')/32"
echo $TF_STATE_BUCKET $AWS_ACCOUNT_ID $TF_ROLE_ARN $MY_IP_CIDR 

terraform state pull > backup_before_case6.tfstate
```

 

2\. Simulate Blocked/Inaccessible S3 Bucket

bash

```
terraform init -reconfigure -backend-config="bucket=nonexistent-blocked-tfstate-999999"
```

 

* **Expected Behavior:** Fails immediately (S3 bucket does not exist / AccessDenied), protecting your cluster from accidental duplicate creation.

3\. Fail Over to Local State & Verify Zero Drift

1. Comment out the backend "s3" { ... } block in terraform/environments/dev/main.tf.  
2. 

```
#  backend "s3" {
    # Pass bucket dynamically during init: terraform init -backend-config="bucket=\$TF_STATE_BUCKET"
#    key          = "aurora-pgvector/dev/terraform.tfstate"
#    region       = "us-east-1"
#    encrypt      = true
#    use_lockfile = true
#  }

```

   

3. Reinitialize locally and restore your snapshot:  
   bash

```
rm -f .terraform/terraform.tfstate
terraform init -reconfigure
cp backup_before_case6.tfstate terraform.tfstate
terraform plan -var="assume_role_arn=$TF_ROLE_ARN" -var="my_ip_cidr=$MY_IP_CIDR"
```

4.   
      
   *(Confirms **No changes** using the recovered local backup.)*

4\. Migrate State Back to S3 & Clean Up

1. Uncomment the backend "s3" { ... } block in terraform/environments/dev/main.tf.  
2. Push state back to S3 and delete local backups:  
   bash

```
terraform init -migrate-state -backend-config="bucket=$TF_STATE_BUCKET"
rm -f backup_before_case6.tfstate terraform.tfstate terraform.tfstate.backup
terraform plan -var="assume_role_arn=$TF_ROLE_ARN" -var="my_ip_cidr=$MY_IP_CIDR"
```

Confirm that the plan says "No changes. Your infrastructure matches the configuration."