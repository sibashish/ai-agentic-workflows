variable "environment" {
  description = "Deployment environment (dev, staging, prod)"
  type        = string
  validation {
    condition     = contains(["dev", "staging", "prod"], var.environment)
    error_message = "Environment must be one of: dev, staging, or prod."
  }
}

variable "vpc_id" {
  description = "Target VPC ID"
  type        = string
  validation {
    condition     = can(regex("^vpc-[a-z0-9]+$", var.vpc_id))
    error_message = "vpc_id must be a valid AWS VPC identifier (vpc-...)."
  }
}

variable "subnet_ids" {
  description = "List of subnet IDs across at least 2 Availability Zones"
  type        = list(string)
  validation {
    condition     = length(var.subnet_ids) >= 2
    error_message = "Aurora requires at least 2 subnets in different Availability Zones."
  }
}

variable "allowed_cidr_blocks" {
  description = "CIDR blocks permitted to connect on TCP 5432"
  type        = list(string)
  validation {
    condition     = alltrue([for c in var.allowed_cidr_blocks : can(cidrhost(c, 0))])
    error_message = "Every entry in allowed_cidr_blocks must be a valid IPv4 CIDR (e.g., 203.0.113.10/32)."
  }
}

variable "engine_version" {
  description = "Aurora PostgreSQL engine version (16+ recommended for pgvector HNSW)"
  type        = string
  default     = "16.15"
}

variable "cluster_parameters" {
  description = "Dynamic list of Aurora PostgreSQL cluster parameters"
  type = list(object({
    name         = string
    value        = string
    apply_method = optional(string, "immediate") # Use "pending-reboot" for static parameters
  }))
  default = [
    {
      name         = "rds.force_ssl"
      value        = "1"
      apply_method = "immediate"
    }
  ]
}

variable "instances" {
  description = "Map of named Aurora instances (prevents count-reordering failover bugs)"
  type = map(object({
    instance_class      = string
    publicly_accessible = bool
  }))
}

variable "skip_final_snapshot" {
  type    = bool
  default = true
}

variable "deletion_protection" {
  type    = bool
  default = false
}
