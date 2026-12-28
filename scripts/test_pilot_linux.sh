#!/usr/bin/env bash
set -euo pipefail
umask 077

repo=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
python=${RUIYI_TEST_PYTHON:-python3}
pg=${RUIYI_TEST_PG_BIN:-$(pg_config --bindir)}
redis_server=${RUIYI_TEST_REDIS_SERVER:-$(command -v redis-server)}
if [[ $(uname -s) != Linux || $(id -u) == 0 ]]; then
  printf 'Run the pilot integration tests on Linux as an unprivileged account.\n' >&2
  exit 2
fi
export PATH="$pg:$PATH" PYTHONDONTWRITEBYTECODE=1
# Keep service settings and libpq overrides out of all fixture connections.
unset PGHOST PGHOSTADDR PGUSER PGPASSWORD PGSERVICE PGSERVICEFILE PGOPTIONS PGPORT PGDATABASE
unset RUIYI_STORAGE_BACKEND RUIYI_V6_DSN RUIYI_V6_STORE RUIYI_V6_STAGE RUIYI_WAREHOUSE_DSN
unset RUIYI_PILOT_AUTH_DB RUIYI_PILOT_AUTH_KEY_FILE RUIYI_PILOT_AUTH_REQUIRED RUIYI_V6_INTEGRATION_DSN
cd -- "$repo"
export PYTHONPATH="$repo/pilot:$repo/pilot/tests"

for page in prototype/index.html pilot/docs/prototypes/{ads-workbench,v5-phase1-closure-prototype}.html pilot/static/{index,search-terms,sync,asin-matrix,business-rules,overview,daily,campaigns,ask,login}.html; do
  "$python" scripts/check_prototype.py "$page"
done
node --check pilot/static/overview-metrics.js
node --check pilot/static/pilot-scope.js
node --check pilot/static/pilot-session.js
node --check pilot/static/matrix-columns.js
node --check pilot/static/pilot-workspace.js
node --check pilot/static/v5-workbench.js
node --check pilot/static/product-operations.js
node --check pilot/static/v5-shell.js
for script in pilot/static/v6/*.js; do node --check "$script"; done
bash -n deploy/sync-workbench.sh
"$python" - <<'PY'
from pathlib import Path

for path in ("deploy/run-ruiyi-lingxing-local.pyw", "deploy/configure-ai-model.py"):
    launcher = Path(path)
    compile(launcher.read_bytes(), str(launcher), "exec")
PY
bash -n deploy/install-pilot-xiyou-cache.sh

work=$(mktemp -d /tmp/ruiyi-pilot-ci.XXXXXXXX)
pg_data="$work/pg"
redis_pid=
cleanup() {
  local status=$?
  trap - EXIT
  if [[ -n "$redis_pid" ]]; then
    kill "$redis_pid" 2>/dev/null || true
    wait "$redis_pid" 2>/dev/null || true
  fi
  if [[ -f "$pg_data/postmaster.pid" ]]; then
    pg_ctl -D "$pg_data" -m fast -w stop >/dev/null 2>&1 || true
  fi
  if [[ $status != 0 ]]; then
    for log in initdb postgres redis; do
      [[ ! -f "$work/$log.log" ]] || tail -25 -- "$work/$log.log" >&2
    done
  fi
  rm -rf -- "$work"
  exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

initdb -D "$pg_data" -U ruiyi_ci --auth-local=trust --auth-host=scram-sha-256 \
  --encoding=UTF8 --no-locale > "$work/initdb.log"
pg_ctl -D "$pg_data" -l "$work/postgres.log" -o "-h '' -k $work -p 55468" -w start
createdb -h "$work" -p 55468 -U ruiyi_ci ruiyi_xiyou_isolated
createdb -h "$work" -p 55468 -U ruiyi_ci ruiyi_warehouse_ci_test
createdb -h "$work" -p 55468 -U ruiyi_ci ruiyi_audit_ci_test
createdb -h "$work" -p 55468 -U ruiyi_ci test_ruiyi_v6_ci_test
"$redis_server" --port 0 --unixsocket "$work/redis.sock" --unixsocketperm 600 \
  --save '' --appendonly no --daemonize no --dir "$work" > "$work/redis.log" 2>&1 &
redis_pid=$!
for ((attempt=0; attempt<40; attempt++)); do
  [[ ! -S "$work/redis.sock" ]] || break
  if ! kill -0 "$redis_pid" 2>/dev/null; then exit 1; fi
  sleep .25
done
test -S "$work/redis.sock"

export RUIYI_PG_INTEGRATION=1 RUIYI_XIYOU_CACHE_INTEGRATION=1
export RUIYI_XIYOU_CACHE_DSN="host=$work port=55468 user=ruiyi_ci dbname=ruiyi_xiyou_isolated"
export RUIYI_XIYOU_CACHE_DATABASE=ruiyi_xiyou_isolated
export RUIYI_XIYOU_REDIS_URL="unix://$work/redis.sock"
export RUIYI_WAREHOUSE_INTEGRATION_DSN="host=$work port=55468 user=ruiyi_ci dbname=ruiyi_warehouse_ci_test"
export RUIYI_AUDIT_INTEGRATION_DSN="host=$work port=55468 user=ruiyi_ci dbname=ruiyi_audit_ci_test"
export RUIYI_V6_INTEGRATION_DSN="host=$work port=55468 user=ruiyi_ci dbname=test_ruiyi_v6_ci_test"
export RUIYI_ANNUAL_INDEX="$work/no-annual-index.sqlite"
unset XYDC_MCP_TOKEN LINGXING_MCP_KEY LINGXING_OPENAPI_APP_ID LINGXING_OPENAPI_APP_SECRET LINGXING_OPENAPI_SID
unset RUIYI_AI_MODEL_PROVIDER RUIYI_AI_MODEL RUIYI_AI_BASE_URL RUIYI_DEEPSEEK_API_KEY DEEPSEEK_API_KEY RUIYI_OPENAI_API_KEY OPENAI_API_KEY
"$python" -m unittest discover -s pilot/tests -q
