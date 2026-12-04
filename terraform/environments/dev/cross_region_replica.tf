provider "aws" {
  alias  = "west"
  region = "us-west-2"

  assume_role {
    role_arn     = var.assume_role_arn
    session_name = "terraform-aurora-pgvector-dr"
  }
}

data "aws_caller_identity" "current" {}

data "aws_vpc" "west_default" {
  provider = aws.west
  default  = true
}

data "aws_subnets" "west_default" {
  provider = aws.west
  filter {
    name   = "vpc-id"
    values = [data.aws_vpc.west_default.id]
  }
}

resource "aws_db_subnet_group" "west" {
  provider   = aws.west
  name       = "fde-pgvector-dev-dr-subnets"
  subnet_ids = data.aws_subnets.west_default.ids
}

resource "aws_security_group" "west" {
  provider    = aws.west
  name        = "fde-pgvector-dev-dr-sg"
  description = "PostgreSQL 5432 access for DR replica (us-west-2)"
  vpc_id      = data.aws_vpc.west_default.id

  ingress {
    from_port   = 5432
    to_port     = 5432
    protocol    = "tcp"
    cidr_blocks = [var.my_ip_cidr]
  }

  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

resource "aws_rds_cluster" "dr_replica" {
  provider                      = aws.west
  cluster_identifier            = "fde-pgvector-dev-dr"
  engine                        = "aurora-postgresql"
  engine_version                = "16.15"
  replication_source_identifier = "arn:aws:rds:us-east-1:${data.aws_caller_identity.current.account_id}:cluster:fde-pgvector-dev"
  db_subnet_group_name          = aws_db_subnet_group.west.name
  vpc_security_group_ids        = [aws_security_group.west.id]
  storage_encrypted             = true
  skip_final_snapshot           = true
  deletion_protection           = false

  lifecycle {
    ignore_changes = [engine_version, replication_source_identifier]
  }
}

resource "aws_rds_cluster_instance" "dr_node" {
  provider            = aws.west
  identifier          = "fde-pgvector-dev-dr-1"
  cluster_identifier  = aws_rds_cluster.dr_replica.id
  instance_class      = "db.t4g.medium"
  engine              = aws_rds_cluster.dr_replica.engine
  engine_version      = aws_rds_cluster.dr_replica.engine_version
  publicly_accessible = true
  apply_immediately   = true

  lifecycle {
    ignore_changes = [engine_version]
  }
}

output "dr_reader_endpoint" {
  value = aws_rds_cluster.dr_replica.reader_endpoint
}
