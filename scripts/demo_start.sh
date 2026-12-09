#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."

start_container() {
  local name="$1"
  shift
  if docker inspect "$name" >/dev/null 2>&1; then
    docker start "$name" >/dev/null
  else
    docker run -d --name "$name" "$@" >/dev/null
  fi
}

start_container credprobe-fixture-redis \
  -p 16380:6379 redis:7.4-alpine \
  redis-server --requirepass synthetic-redis-repo-only

start_container credprobe-fixture-postgres \
  -e POSTGRES_DB=fixture_database \
  -e POSTGRES_USER=fixture_reader \
  -e POSTGRES_PASSWORD=synthetic-postgres-only \
  -p 55440:5432 postgres:16-alpine

start_container credprobe-fixture-mysql \
  -e MYSQL_ROOT_PASSWORD=synthetic-root-only \
  -e MYSQL_DATABASE=fixture_app \
  -e MYSQL_USER=fixture_user \
  -e MYSQL_PASSWORD=synthetic-mysql-only \
  -p 53306:3306 mysql:8.4

start_container credprobe-fixture-mongo \
  -e MONGO_INITDB_ROOT_USERNAME=fixture_mongo \
  -e MONGO_INITDB_ROOT_PASSWORD=synthetic-mongo-only \
  -p 57017:27017 mongo:7

if ! curl --noproxy '*' -fsS -u fixture_elastic:synthetic-elastic-only \
  http://127.0.0.1:59200/ >/dev/null 2>&1; then
  nohup python3 scripts/demo_fake_elasticsearch.py \
    >/tmp/credforge-demo-elasticsearch.log 2>&1 &
fi

if ! curl --noproxy '*' -fsS http://127.0.0.1:8000/ >/dev/null 2>&1; then
  nohup env UV_CACHE_DIR=/tmp/uv-cache \
    uv run uvicorn src.web.app:app --host 0.0.0.0 --port 8000 \
    >/tmp/credforge-demo-web.log 2>&1 &
fi

sleep 3
echo "CredForge demo services started."
echo "Run: scripts/demo_check.sh"
