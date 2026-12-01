# AWS IAM Authentication, `AssumeRole` Best Practices & Session Lifetimes

> **Location:** `docs/aws-iam-assumerole-best-practices.md`

---

## 1. Are You Using `TerraformDeployRole` When You Are NOT Running Terraform?

**No.** Whenever you run standard AWS CLI commands (`aws s3 ls`, `aws rds describe-db-clusters`, `aws rds stop-db-cluster`) or run your Python RAG application (`vectordb_rag_troubleshooting.py`), you are authenticated **solely as your personal IAM user (`arn:aws:iam::<Your Account ID>:user/sibashish`)**—not `TerraformDeployRole`.

| **Tool / Workflow** | **Active AWS Identity** | **How It Authenticates** |
| :--- | :--- | :--- |
| **AWS CLI (`aws rds ...`, `aws s3 ...`)** | `user/sibashish` | Uses your active CLI credentials (`aws login` cache or `~/.aws/credentials`). |
| **Python App (`boto3` Secrets Manager)** | `user/sibashish` | Uses your active CLI/environment credentials to call `secretsmanager:GetSecretValue`. |
| **Terraform (`terraform plan` / `apply` / `destroy`)** | `assumed-role/TerraformDeployRole` | Logs in as `user/sibashish` first, then automatically calls **AWS STS `AssumeRole`** because `assume_role { role_arn = ... }` is declared in `terraform/environments/dev/main.tf`. |

---

## 2. Why Use `AssumeRole` (`TerraformDeployRole`)? (Enterprise Best Practices)

1. **Blast-Radius Isolation (Least Privilege):** Your personal IAM user (`sibashish`) only needs everyday read/ops permissions plus `sts:AssumeRole` on `TerraformDeployRole`. High-impact infrastructure mutations (`CreateDBCluster`, `DeleteDBCluster`, `CreateVpc`) live exclusively on `TerraformDeployRole`.
2. **Short-Lived Credentials (`ASIA...` Tokens):** Even if Terraform logs or debug traces ever leak temporary credentials, AWS STS tokens automatically self-destruct after 1 hour.
3. **Clear CloudTrail Audit Attribution:** In **AWS CloudTrail**, every infrastructure change records both **who** initiated it (`user/sibashish`) and **which role** executed it (`TerraformDeployRole/terraform-aurora-pgvector-dev`).
4. **Zero-Change CI/CD Portability:** When you later move Terraform into GitHub Actions, CI uses the exact same `TerraformDeployRole` via OIDC without changing a single line of `.tf` code.
5. **Never Export `AssumeRole` Tokens Globally in Your Shell:** Let Terraform assume `TerraformDeployRole` automatically via its `provider "aws"` block rather than exporting `AssumeRole` credentials into your terminal for general CLI work.

---

## 3. How to Log In as Yourself vs. With `AssumeRole`

### A. Logging In as Yourself (`user/sibashish`) — Everyday CLI & Python Work

#### Method 1: Browser-Based `aws login` (Temporary Session — Zero Static Keys on Disk)
Use this when you want zero permanent keys stored on your MacBook:

```bash
# 1. Clear any expired temporary session variables from your current shell
unset AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY AWS_SESSION_TOKEN AWS_CREDENTIAL_EXPIRATION

# 2. Authenticate via browser as user/sibashish
aws login

# 3. Export temporary tokens into standard env vars so Terraform & boto3 can read them
eval "\$(aws configure export-credentials --format env)"

# 4. Verify your identity
aws sts get-caller-identity
```

*(Tip: Add a 1-word shortcut `alias awsrefresh='unset AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY AWS_SESSION_TOKEN AWS_CREDENTIAL_EXPIRATION && aws login && eval "$(aws configure export-credentials --format env)"'` to `~/.zshrc`.)*

#### Method 2: Long-Lived IAM User Keys (`aws configure`) — Best Developer Ergonomics
Use this if you don't want to re-authenticate in the browser every hour. Your base identity stays logged in via `~/.aws/credentials`, while Terraform **still** impersonates `TerraformDeployRole` using temporary 1-hour STS tokens:

```bash
aws configure
# Enter your IAM Access Key ID (AKIA...), Secret Access Key, region (us-east-1), and output (json)

# Verify your identity (works across all new terminal tabs with zero exports needed)
aws sts get-caller-identity
```

---

### B. Running With `AssumeRole` (`TerraformDeployRole`)

#### Automatic via Terraform (Recommended — Default Setup)
You do **not** run `aws sts assume-role` manually. Simply run `terraform plan`, `terraform apply`, or `terraform destroy` inside `terraform/environments/dev` while logged in as `user/sibashish`, and Terraform automatically assumes `TerraformDeployRole`:

```bash
cd /Users/sibashish/projects/ai-agentic-workflows/terraform/environments/dev
terraform plan \
  -var="assume_role_arn=arn:aws:iam::094793112767:role/TerraformDeployRole" \
  -var="my_ip_cidr=\$(curl -4 -s https://amazonaws.com)/32"
```

#### Optional: Named AWS CLI Profile for `TerraformDeployRole` (`~/.aws/config`)
If you ever want to run an `aws` CLI command directly as `TerraformDeployRole` without manually handling STS JSON tokens, add a `source_profile` block to `~/.aws/config`:

```ini
[default]
region = us-east-1
output = json

[profile terraform-deploy]
role_arn = arn:aws:iam::094793112767:role/TerraformDeployRole
source_profile = default
role_session_name = cli-terraform-deploy
```

Then invoke any single command as the role using `--profile terraform-deploy`:

```bash
aws sts get-caller-identity --profile terraform-deploy
# Output Arn: arn:aws:sts::094793112767:assumed-role/TerraformDeployRole/cli-terraform-deploy
```

---

## 4. Credential Expiration Lifetimes & How to Adjust Them

| **Credential Type** | **Access Key Prefix** | **Default Expiration** | **Configurable Range** | **Where It Is Controlled** |
| :--- | :--- | :--- | :--- | :--- |
| **Browser `aws login` Session** | `ASIA...` | **1 hour** (auto-refreshable while browser session stays valid, up to 12 hrs) | 15 mins – 12 hours | IAM User / Console Sign-In Session settings |
| **`AssumeRole` (`TerraformDeployRole`)** | `ASIA...` | **1 hour** (3,600 seconds) | **15 mins – 12 hours** (900 – 43,200 sec) | `MaxSessionDuration` on `TerraformDeployRole` + `duration_seconds` in Terraform/CLI |
| **Role Chaining (`AssumeRole` → `AssumeRole`)** | `ASIA...` | **1 hour** (hard AWS cap) | **Max 1 hour** (cannot be increased) | Hardcoded AWS STS security limit |
| **IAM User Access Keys (`aws configure`)** | `AKIA...` | **Never expires** | Until rotated/deactivated | IAM User → Security Credentials (rotate every 90 days per best practice) |

---

### How to Increase `TerraformDeployRole` Session Duration (Up to 12 Hours)

1. **Step 1 — Raise the Role's Maximum Session Duration in IAM (One-Time):**
   ```bash
   # Set MaxSessionDuration to 43200 seconds (12 hours)
   aws iam update-role \
     --role-name TerraformDeployRole \
     --max-session-duration 43200

   # Verify the new MaxSessionDuration
   aws iam get-role --role-name TerraformDeployRole \
     --query "Role.[RoleName,MaxSessionDuration]" --output table
   ```
2. **Step 2 — Request the Longer Duration in Terraform (`terraform/environments/dev/main.tf`):**
   Update your `assume_role` block inside `provider "aws"` to request `4h` or `12h`:
   ```hcl
   provider "aws" {
     region = var.aws_region

     assume_role {
       role_arn     = var.assume_role_arn
       session_name = "terraform-aurora-pgvector-dev"
       duration     = "4h" # Valid up to MaxSessionDuration (12h)
     }
   }
   ```
3. *(Optional)* If using the `~/.aws/config` CLI profile, add `duration_seconds = 14400` (4 hours) under `[profile terraform-deploy]`.
