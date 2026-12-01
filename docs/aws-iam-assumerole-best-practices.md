# AWS IAM Authentication, `AssumeRole` Best Practices & Session Lifetimes

> **Location:** `docs/aws-iam-assumerole-best-practices.md`

---

## 1. What Are Assumed Roles & Where Should We Use Them?

### What Is an Assumed Role?
An **IAM Role** is an AWS identity with a specific set of permissions that is **not tied to a single person or permanent password**. Instead of logging in with long-term keys, a trusted user or service temporarily steps into ("assumes") the role via **AWS STS (Security Token Service)** and receives short-lived credentials (`AccessKeyId` starting with `ASIA...`, `SecretAccessKey`, and `SessionToken`) that automatically expire.

### Where Should We Use Assumed Roles?
* **Infrastructure-as-Code Deployments (Terraform):** Your personal IAM user (`sibashish`) stays lightweight, while Terraform temporarily assumes `TerraformDeployRole` to create, modify, or destroy VPCs, Aurora clusters, and Secrets Manager entries.
* **CI/CD Pipelines (GitHub Actions / GitLab CI):** Automated workflows assume a deployment role via OpenID Connect (OIDC) without storing static AWS access keys in repository secrets.
* **Cross-Account Access:** Accessing staging or production AWS accounts from a central developer/identity account without maintaining duplicate IAM users in every account.
* **AWS Compute & Services (EC2, ECS, Lambda):** Applications running on AWS assume an execution role automatically via instance/task metadata instead of reading `.env` credentials.

---

## 2. How to Use Assumed Roles

### A. Automatic Role Assumption via Terraform (Recommended — Default Setup)
You do **not** run `aws sts assume-role` manually when deploying infrastructure. Simply stay authenticated as your personal IAM user (`user/sibashish`), and Terraform automatically assumes `TerraformDeployRole` behind the scenes because `assume_role` is configured in `terraform/environments/dev/main.tf`:

```hcl
provider "aws" {
  region = var.aws_region

  assume_role {
    role_arn     = var.assume_role_arn
    session_name = "terraform-aurora-pgvector-dev"
  }
}
```

Run your Terraform commands normally from `terraform/environments/dev`:

```bash
cd /Users/sibashish/projects/ai-agentic-workflows/terraform/environments/dev

MY_IP_CIDR="$(curl -4 -s https://checkip.amazonaws.com)/32"
terraform plan \
  -var="assume_role_arn=arn:aws:iam::<YOUR_ACCOUNT_ID>:role/TerraformDeployRole" \
  -var="my_ip_cidr=${MY_IP_CIDR}"
```

### B. One-Off AWS CLI Commands as `TerraformDeployRole` (`~/.aws/config`)
If you ever want to run a specific `aws` CLI command using `TerraformDeployRole` permissions without manually handling STS JSON tokens, configure a named profile in `~/.aws/config`:

```ini
[default]
region = us-east-1
output = json

[profile terraform-deploy]
role_arn = arn:aws:iam::<YOUR_ACCOUNT_ID>:role/TerraformDeployRole
source_profile = default
role_session_name = cli-terraform-deploy
```

Then pass `--profile terraform-deploy` to any single CLI command:

```bash
aws sts get-caller-identity --profile terraform-deploy
# Output Arn: arn:aws:sts::<YOUR_ACCOUNT_ID>:assumed-role/TerraformDeployRole/cli-terraform-deploy
```

---

## 3. Are You Using `TerraformDeployRole` When You Are NOT Running Terraform?

**No.** Whenever you run standard AWS CLI commands (`aws s3 ls`, `aws rds describe-db-clusters`, `aws rds stop-db-cluster`) or run your Python RAG application (`vectordb_rag_troubleshooting.py`), you are authenticated **solely as your personal IAM user (`arn:aws:iam::<YOUR_ACCOUNT_ID>:user/sibashish`)**—not `TerraformDeployRole`.

| **Tool / Workflow** | **Active AWS Identity** | **How It Authenticates** |
| :--- | :--- | :--- |
| **AWS CLI (`aws rds ...`, `aws s3 ...`)** | `user/sibashish` | Uses your active CLI credentials (`aws login` cache or `~/.aws/credentials`). |
| **Python App (`boto3` Secrets Manager)** | `user/sibashish` | Uses your active CLI/environment credentials to call `secretsmanager:GetSecretValue`. |
| **Terraform (`terraform plan` / `apply` / `destroy`)** | `assumed-role/TerraformDeployRole` | Logs in as `user/sibashish` first, then automatically calls **AWS STS `AssumeRole`** via the `provider "aws"` block. |

---

## 4. Enterprise Best Practices for `AssumeRole`

1. **Blast-Radius Isolation (Least Privilege):** Keep everyday read/ops permissions on your personal IAM user (`sibashish`), and isolate destructive infrastructure permissions (`CreateDBCluster`, `DeleteDBCluster`, `CreateVpc`) inside `TerraformDeployRole`.
2. **Short-Lived Credentials (`ASIA...` Tokens):** Even if Terraform debug logs ever expose temporary credentials, STS tokens automatically self-destruct after their session window.
3. **Clear CloudTrail Audit Attribution:** In **AWS CloudTrail**, every infrastructure change logs both **who** initiated it (`user/sibashish`) and **which role** executed it (`TerraformDeployRole/terraform-aurora-pgvector-dev`).
4. **Never Export `AssumeRole` Tokens Globally in Your Shell:** Let Terraform assume `TerraformDeployRole` automatically via its `provider "aws"` block rather than exporting `AssumeRole` tokens into your terminal for general CLI work.

---

## 5. Logging In as Yourself & Avoiding iTerm Tab Token Collisions

### Why Using the Same iTerm Tab for Terraform & AWS CLI Causes Expiry Errors
* **Normal `aws login` Behavior:** On its own, `aws login` writes a refreshable session to disk (`~/.aws/login/cache`). In a clean terminal tab, `aws` CLI commands automatically refresh tokens behind the scenes.
* **How `eval` Impacts the Same iTerm Tab:** Terraform does not read `~/.aws/login/cache` natively, so we run `eval "$(aws configure export-credentials --format env)"` to inject a **1-hour static snapshot** of `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, and `AWS_SESSION_TOKEN` into that iTerm tab's memory.
* **The Collision:** In AWS's credential priority hierarchy, **shell environment variables always override `~/.aws/login/cache`**. One hour later, those exported variables expire—so even if you run `aws login` again in that same iTerm tab, **both Terraform and `aws` CLI commands fail with `ExpiredToken`** because they keep reading the dead environment variables frozen in that tab.

### How to Prevent iTerm Token Collisions
1. **Option 1 — Clear Stale Variables Before Re-Logging In (Same Tab):**
   ```bash
   # 1. Wipe expired session variables from the active iTerm tab
   unset AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY AWS_SESSION_TOKEN AWS_CREDENTIAL_EXPIRATION

   # 2. Re-authenticate via browser as user/sibashish
   aws login

   # 3. Export fresh credentials only when running Terraform or Python boto3 in this tab
   eval "$(aws configure export-credentials --format env)"
   ```
2. **Option 2 — Separate iTerm Tabs:** Keep **Tab 1** clean for `aws` CLI commands (never run `eval` there), and use **Tab 2** dedicated to Terraform and Python runs.
3. **Option 3 — Long-Lived IAM User Keys (`aws configure` — Best Developer Ergonomics):** Configure standard IAM user keys once via `aws configure` (`~/.aws/credentials`). You will never need `aws login` or `eval` in *any* iTerm tab—both `aws` CLI and Terraform will work seamlessly in the same tab indefinitely while Terraform **still** assumes `TerraformDeployRole` using short-lived STS tokens.

---

## 6. Credential Expiration Lifetimes & How to Adjust Them

| **Credential Type** | **Access Key Prefix** | **Default Expiration** | **Configurable Range** | **Where It Is Controlled** |
| :--- | :--- | :--- | :--- | :--- |
| **Browser `aws login` Session** | `ASIA...` | **1 hour** (auto-refreshable while browser session stays valid, up to 12 hrs) | 15 mins – 12 hours | IAM User / Console Sign-In Session settings |
| **`AssumeRole` (`TerraformDeployRole`)** | `ASIA...` | **1 hour** (3,600 seconds) | **15 mins – 12 hours** (900 – 43,200 sec) | `MaxSessionDuration` on `TerraformDeployRole` + `duration` in Terraform/CLI |
| **Role Chaining (`AssumeRole` → `AssumeRole`)** | `ASIA...` | **1 hour** (hard AWS cap) | **Max 1 hour** (cannot be increased) | Hardcoded AWS STS security limit |
| **IAM User Access Keys (`aws configure`)** | `AKIA...` | **Never expires** | Until rotated/deactivated | IAM User → Security Credentials (rotate every 90 days per best practice) |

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
