terraform {
  required_version = ">= 1.10.0"

  backend "s3" {
    # Pass bucket dynamically during init: terraform init -backend-config="bucket=\$TF_STATE_BUCKET"
    key          = "aurora-pgvector/dev/terraform.tfstate"
    region       = "us-east-1"
    encrypt      = true
    use_lockfile = true
  }
}

variable "aws_region" {
  default = "us-east-1"
}

variable "assume_role_arn" {
  type = string
}

variable "my_ip_cidr" {
  type = string
}

variable "cost_center" {
  default = "CC-AI-RND-001"
}

variable "owner_email" {
  default = "sibashish@example.com"
}

provider "aws" {
  region = var.aws_region

  assume_role {
    role_arn     = var.assume_role_arn
    session_name = "terraform-aurora-pgvector-dev"
  }

  # FinOps Cost-Allocation Tags automatically applied to every provisioned AWS resource
  default_tags {
    tags = {
      Project     = "ai-agentic-workflows"
      Environment = "dev"
      CostCenter  = var.cost_center
      Owner       = var.owner_email
      ManagedBy   = "Terraform"
    }
  }
}

data "aws_vpc" "default" {
  default = true
}

data "aws_subnets" "default" {
  filter {
    name   = "vpc-id"
    values = [data.aws_vpc.default.id]
  }
}

module "aurora_pgvector" {
  source              = "../../modules/aurora-pgvector"
  environment         = "dev"
  vpc_id              = data.aws_vpc.default.id
  subnet_ids          = data.aws_subnets.default.ids
  allowed_cidr_blocks = [var.my_ip_cidr]
  skip_final_snapshot = true
  deletion_protection = false

  cluster_parameters = [
    { name = "rds.force_ssl", value = "1", apply_method = "immediate" },
    { name = "work_mem", value = "131072", apply_method = "immediate" },
    { name = "statement_timeout", value = "30000", apply_method = "immediate" },
    { name = "shared_preload_libraries", value = "pg_stat_statements", apply_method = "pending-reboot" },
    { name = "rds.logical_replication", value = "1", apply_method = "pending-reboot" }
  ]


   instances = {
    writer-1 = {
      instance_class      = "db.t4g.medium"
      publicly_accessible = true
      availability_zone   = "us-east-1a"
    }
    reader-1 = {
      instance_class      = "db.t4g.medium"
      publicly_accessible = true
      availability_zone   = "us-east-1b"
    }
  }

}

output "writer_endpoint" {
  value = module.aurora_pgvector.writer_endpoint
}

output "master_secret_arn" {
  value = module.aurora_pgvector.master_secret_arn
}

output "reader_endpoint" {
  value = module.aurora_pgvector.reader_endpoint
}

# Optional: Dedicated Custom Endpoint targeting only reader-1
resource "aws_rds_cluster_endpoint" "analytics_reader" {
  cluster_identifier          = "fde-pgvector-dev"
  cluster_endpoint_identifier = "fde-pgvector-dev-analytics"
  custom_endpoint_type        = "READER"
  static_members              = ["fde-pgvector-dev-reader-1"]

  depends_on = [module.aurora_pgvector]
}

output "custom_reader_endpoint" {
  value = aws_rds_cluster_endpoint.analytics_reader.endpoint
}

