#!/usr/bin/env bash
set -euo pipefail
umask 077

here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
pg=/www/server/pgsql/bin
redis=/www/server/redis/src/redis-server
python=/opt/ruiyi-pilot/.venv/bin/python
redis_bin=/opt/ruiyi-pilot/bin/redis-server
pg_data=/var/lib/ruiyi-xiyou-postgres
envfile=/etc/ruiyi-pilot/xiyou-cache.env
system=/etc/systemd/system
dropin="$system/ruiyi-pilot.service.d/92-xiyou-cache.conf"

[[ $(id -u) == 0 ]]
exec 9>/run/lock/ruiyi-xiyou-install.lock
flock -n 9
systemctl is-active --quiet ruiyi-pilot
app_path=$(systemctl show ruiyi-pilot -p WorkingDirectory --value)
[[ -f "$app_path/sync_status.py" && -x "$redis" && -x "$pg/initdb" && -x "$python" && ! -L "$pg_data" ]]
runuser -u ruiyi-pilot -- "$python" -c 'import psycopg, redis'

matches_or_missing() {
  local destination=$1 source=$2
  if [[ -L "$destination" ]] || { [[ -e "$destination" ]] && ! cmp -s -- "$destination" "$source"; }; then
    printf '已存在不同内容，未覆盖 %s\n' "$destination" >&2
    return 1
  fi
}

put_file() {
  local mode=$1 source=$2 destination=$3
  if [[ ! -e "$destination" ]]; then
    local staging
    staging=$(mktemp "${destination}.next.XXXXXXXX")
    if ! install -m "$mode" -- "$source" "$staging" || ! mv -T -- "$staging" "$destination"; then
      rm -f -- "$staging"
      return 1
    fi
  fi
}

matches_or_missing "$redis_bin" "$redis"
matches_or_missing "$envfile" "$here/ruiyi-xiyou-cache.env"
matches_or_missing "$dropin" "$here/ruiyi-pilot-xiyou.conf"
for service in ruiyi-xiyou-postgres.service ruiyi-xiyou-redis.service; do
  matches_or_missing "$system/$service" "$here/$service"
done

install -d -m 0755 /opt/ruiyi-pilot/bin "$system/ruiyi-pilot.service.d"
install -d -m 0700 /etc/ruiyi-pilot
put_file 0755 "$redis" "$redis_bin"
put_file 0600 "$here/ruiyi-xiyou-cache.env" "$envfile"
for service in ruiyi-xiyou-postgres.service ruiyi-xiyou-redis.service; do
  put_file 0644 "$here/$service" "$system/$service"
done

if [[ ! -f "$pg_data/PG_VERSION" ]]; then
  install -d -m 0700 -o ruiyi-pilot -g ruiyi-pilot "$pg_data"
  runuser -u ruiyi-pilot -- "$pg/initdb" -D "$pg_data" --username=ruiyi-pilot \
    --auth-local=peer --auth-host=scram-sha-256 --encoding=UTF8 --locale=C
fi
systemd-analyze verify "$system/ruiyi-xiyou-postgres.service" "$system/ruiyi-xiyou-redis.service"
systemctl daemon-reload
systemctl start ruiyi-xiyou-postgres.service ruiyi-xiyou-redis.service

services_ready() {
  runuser -u ruiyi-pilot -- "$pg/pg_isready" -q -h /run/ruiyi-xiyou-postgres -p 55471 -d postgres &&
    runuser -u ruiyi-pilot -- "$python" -c '
import redis
client = redis.Redis(unix_socket_path="/run/ruiyi-xiyou-redis/cache.sock", socket_timeout=1)
raise SystemExit(0 if client.ping() else 1)
' >/dev/null 2>&1
}

for ((attempt=0; attempt<30; attempt++)); do
  if services_ready; then
    break
  fi
  sleep 1
done
if ! services_ready; then
  printf 'PostgreSQL 或 Redis 私有套接字等待超时\n' >&2
  exit 1
fi
runuser -u ruiyi-pilot -- "$pg/psql" -X -w -q -v ON_ERROR_STOP=1 \
  -h /run/ruiyi-xiyou-postgres -p 55471 -d postgres <<'SQL'
SELECT 'CREATE DATABASE ruiyi_xiyou_test'
WHERE NOT EXISTS (SELECT FROM pg_catalog.pg_database WHERE datname = 'ruiyi_xiyou_test')
\gexec
SQL

cd -- "$app_path"
set -a
. "$envfile"
set +a
runuser -u ruiyi-pilot -- "$python" xiyou_keyword.py init

added=0
verified=0
cleanup() {
  if [[ $added == 1 && $verified == 0 ]]; then
    rm -f -- "$dropin"
    systemctl daemon-reload
    systemctl restart ruiyi-pilot
  fi
}
trap cleanup EXIT
if [[ ! -e "$dropin" ]]; then
  put_file 0644 "$here/ruiyi-pilot-xiyou.conf" "$dropin"
  added=1
  systemctl daemon-reload
  systemctl restart ruiyi-pilot
fi

"$python" - <<'PY'
import json
import time
from urllib.error import URLError
from urllib.request import urlopen

for attempt in range(30):
    try:
        with urlopen("http://127.0.0.1:8765/api/v1/sync/status", timeout=3) as response:
            state = json.load(response)["xiyou"]["status"]
        if state == "ready":
            print("Xiyou cache telemetry ready")
            break
    except (URLError, TimeoutError):
        pass
    time.sleep(1)
else:
    raise SystemExit("Xiyou cache telemetry did not become ready")
PY
systemctl enable ruiyi-xiyou-postgres.service ruiyi-xiyou-redis.service
verified=1
