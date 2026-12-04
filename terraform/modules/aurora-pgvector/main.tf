resource "aws_db_subnet_group" "this" {
  name       = "fde-pgvector-${var.environment}-subnets"
  subnet_ids = var.subnet_ids
}

resource "aws_security_group" "this" {
  name        = "fde-pgvector-${var.environment}-sg"
  description = "PostgreSQL 5432 access for Aurora pgvector (${var.environment})"
  vpc_id      = var.vpc_id

  ingress {
    from_port   = 5432
    to_port     = 5432
    protocol    = "tcp"
    cidr_blocks = var.allowed_cidr_blocks
  }

  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

resource "aws_rds_cluster_parameter_group" "this" {
  name   = "fde-pgvector-${var.environment}-params"
  family = "aurora-postgresql16"

  dynamic "parameter" {
    for_each = var.cluster_parameters
    content {
      name         = parameter.value.name
      value        = parameter.value.value
      apply_method = parameter.value.apply_method
    }
  }

  lifecycle {
    create_before_destroy = true
  }
}

resource "aws_rds_cluster" "this" {
  cluster_identifier              = "fde-pgvector-${var.environment}"
  engine                          = "aurora-postgresql"
  engine_version                  = var.engine_version
  database_name                   = "consensus_db"
  master_username                 = "dba_admin"
  manage_master_user_password     = true
  db_subnet_group_name            = aws_db_subnet_group.this.name
  vpc_security_group_ids          = [aws_security_group.this.id]
  db_cluster_parameter_group_name = aws_rds_cluster_parameter_group.this.name
  storage_encrypted               = true
  apply_immediately               = var.environment == "dev" ? true : false
  skip_final_snapshot             = var.skip_final_snapshot
  deletion_protection             = var.deletion_protection

  lifecycle {
    ignore_changes = [engine_version]
  }
}

resource "aws_rds_cluster_instance" "nodes" {
  for_each            = var.instances
  identifier          = "fde-pgvector-${var.environment}-${each.key}"
  cluster_identifier  = aws_rds_cluster.this.id
  instance_class      = each.value.instance_class
  engine              = aws_rds_cluster.this.engine
  engine_version      = aws_rds_cluster.this.engine_version
  publicly_accessible = each.value.publicly_accessible
  availability_zone   = each.value.availability_zone
  apply_immediately   = var.environment == "dev" ? true : false

  lifecycle {
    ignore_changes = [engine_version]
  }
}
