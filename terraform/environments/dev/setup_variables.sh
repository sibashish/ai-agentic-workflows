cd ~/projects/ai-agentic-workflows/terraform/environments/dev
unset AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY AWS_SESSION_TOKEN AWS_CREDENTIAL_EXPIRATION && aws login && eval "$(aws configure export-credentials --format env)"
 
export AWS_ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)
export TF_STATE_BUCKET="sibashish-tfstate-${AWS_ACCOUNT_ID}-us-east-1"
export TF_ROLE_ARN="arn:aws:iam::${AWS_ACCOUNT_ID}:role/TerraformDeployRole"
export MY_IP_CIDR="$(curl -s https://checkip.amazonaws.com | tr -d '[:space:]')/32"
echo $TF_STATE_BUCKET $AWS_ACCOUNT_ID $TF_ROLE_ARN $MY_IP_CIDR

