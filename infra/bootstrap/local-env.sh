#!/bin/sh
set -eu
umask 077
set -C
output=${1:-.env.a07}
db_password=$(openssl rand -hex 32)
s3_password=$(openssl rand -hex 32)
cat > "$output" <<VARS
POSTGRES_PASSWORD=$db_password
DATABASE_URL=postgresql+asyncpg://ilfa:$db_password@postgres:5432/ilfa
AWS_ACCESS_KEY_ID=ilfa-local
AWS_SECRET_ACCESS_KEY=$s3_password
ILFA_PROXY_TOKEN=$(openssl rand -hex 32)
ILFA_DEMO_PROVIDER_TOKEN=$(openssl rand -hex 32)
GRAFANA_PASSWORD=$(openssl rand -hex 32)
ILFA_PUBLIC_ORIGIN=http://localhost:8080
VARS
