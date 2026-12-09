#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."

curl --noproxy '*' -fsS http://127.0.0.1:8000/ >/dev/null
echo "OK  Web http://127.0.0.1:8000"

docker run --rm argus_runtime:0.2.0 python -c \
  "import redis; c=redis.Redis(host='172.17.0.1',port=16380,password='synthetic-redis-repo-only',socket_timeout=5); assert c.ping(); print('OK  Redis')"

docker run --rm argus_runtime:0.2.0 python -c \
  "import psycopg2; c=psycopg2.connect(host='172.17.0.1',port=55440,dbname='fixture_database',user='fixture_reader',password='synthetic-postgres-only',connect_timeout=5); print('OK  PostgreSQL'); c.close()"

docker run --rm argus_runtime:0.2.0 python -c \
  "import pymysql; c=pymysql.connect(host='172.17.0.1',port=53306,user='fixture_user',password='synthetic-mysql-only',database='fixture_app',connect_timeout=5); print('OK  MySQL'); c.close()"

docker run --rm argus_runtime:0.2.0 python -c \
  "from pymongo import MongoClient; c=MongoClient('mongodb://fixture_mongo:synthetic-mongo-only@172.17.0.1:57017/fixture_logs?authSource=admin',serverSelectionTimeoutMS=5000); c.admin.command('ping'); print('OK  MongoDB'); c.close()"

docker run --rm argus_runtime:0.2.0 python -c \
  "import requests; r=requests.get('http://host.docker.internal:59200',auth=('fixture_elastic','synthetic-elastic-only'),timeout=5); r.raise_for_status(); print('OK  Elasticsearch')"


echo "All CredForge demo checks passed."