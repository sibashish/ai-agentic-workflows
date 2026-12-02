FROM python:3.12.8-slim-bookworm

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    PGSSLMODE=verify-full \
    PGSSLROOTCERT=/etc/ssl/certs/rds-global-bundle.pem

# 1. Install PostgreSQL client, MySQL/MariaDB client, curl, unzip, jq, and CA certs
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    unzip \
    postgresql-client \
    default-mysql-client \
    jq \
    && rm -rf /var/lib/apt/lists/*

# 2. Install AWS CLI v2 (supports both Apple Silicon arm64 and Cloud x86_64)
RUN ARCH=$(uname -m) && \
    curl -fsSL "https://awscli.amazonaws.com/awscli-exe-linux-${ARCH}.zip" -o /tmp/awscliv2.zip && \
    unzip -q /tmp/awscliv2.zip -d /tmp && \
    /tmp/aws/install && \
    rm -rf /tmp/aws /tmp/awscliv2.zip

# 3. Install Python AWS & database drivers
RUN pip install --no-cache-dir \
    boto3 \
    "psycopg[binary]" \
    pymysql

# 4. Copy AWS RDS Global CA bundle and DBRE health-check script
COPY certs/global-bundle.pem /etc/ssl/certs/rds-global-bundle.pem
COPY docker/dbre-toolbox/db_connect_check.py /opt/dbre/db_connect_check.py

# 5. Enforce non-root execution for container security
RUN useradd -m -u 1000 dbre && chown -R dbre:dbre /opt/dbre
USER dbre
WORKDIR /opt/dbre

CMD ["python3", "/opt/dbre/db_connect_check.py"]
