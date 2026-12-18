#!/usr/bin/env bash
# Free2Z application check: start ledger test pooler.
set -euo pipefail
work="${RUNNER_TEMP:?}/ledger-pooler"
mkdir -p "$work"
cat > "$work/pgbouncer.ini" <<EOF
[databases]
* = host=127.0.0.1 port=5432 user=free2z password=free2z
[pgbouncer]
listen_addr=127.0.0.1
listen_port=6432
auth_type=trust
auth_file=/etc/pgbouncer/userlist.txt
pool_mode=transaction
max_client_conn=100
default_pool_size=1
max_db_connections=1
reserve_pool_size=0
server_idle_timeout=1
max_prepared_statements=0
ignore_startup_parameters=extra_float_digits
admin_users=free2z
pidfile=/tmp/pgbouncer.pid
unix_socket_dir=/tmp
EOF
printf '"free2z" "free2z"\n' > "$work/userlist.txt"
chmod 755 "$work"
chmod 644 "$work"/*
image=ghcr.io/cloudnative-pg/pgbouncer:1.25.2-202609221033-trixie@sha256:b15c428057d1ffbc19fb70496911a5f1a47066dcc1315bf794f4e85ade29e2e5
# Anonymous ghcr.io pulls share a per-runner-IP budget and intermittently fail
# with `toomanyrequests` across the parallel backend shards. Pull with the
# job's read-only GITHUB_TOKEN when the workflow supplies one, through a
# throwaway Docker config that is emptied as soon as the pull finishes, so the
# credential never reaches the test code that runs later in the job. The image
# is public: a refused login (e.g. a fork token) or no token falls back to an
# anonymous pull. The pull is digest-pinned and retried a bounded number of
# times; the container then starts from that local copy and never re-pulls.
pull_config=$(mktemp -d "${RUNNER_TEMP:?}/ghcr-pull.XXXXXX")
forget_pull_credential() {
  DOCKER_CONFIG="$pull_config" docker logout ghcr.io >/dev/null 2>&1 || true
  printf '{}\n' > "$pull_config/config.json"
}
trap forget_pull_credential EXIT
if [ -n "${GHCR_PULL_TOKEN:-}" ] && [ -n "${GHCR_PULL_USER:-}" ]; then
  if printf '%s' "$GHCR_PULL_TOKEN" | DOCKER_CONFIG="$pull_config" docker login ghcr.io \
      --username "$GHCR_PULL_USER" --password-stdin >/dev/null 2>&1; then
    echo 'Pulling the ledger pooler image with the job token.'
  else
    echo '::warning::ghcr.io login refused; pulling the public pooler image anonymously.'
  fi
fi
unset GHCR_PULL_TOKEN
for attempt in 1 2 3 4 5; do
  if DOCKER_CONFIG="$pull_config" docker pull --quiet "$image"; then
    break
  fi
  if [ "$attempt" -eq 5 ]; then
    echo '::error::Could not pull the ledger pooler image after 5 attempts.'
    exit 1
  fi
  echo "::warning::Ledger pooler image pull attempt $attempt failed; retrying."
  sleep $((attempt * 10))
done
forget_pull_credential
docker run -d --pull never --name ledger-ci-pooler --network host \
  --entrypoint /usr/bin/pgbouncer -v "$work:/etc/pgbouncer:ro" \
  "$image" \
  /etc/pgbouncer/pgbouncer.ini
python - <<'PY'
import time
import psycopg
for attempt in range(50):
    try:
        with psycopg.connect(host='127.0.0.1', port=6432, dbname='free2z', user='free2z', connect_timeout=1) as conn:
            assert conn.execute('SELECT 1').fetchone() == (1,)
        break
    except psycopg.OperationalError:
        if attempt == 49:
            raise
        time.sleep(.1)
PY
printf 'LEDGER_TEST_POOLER_PORT=6432\nLEDGER_TEST_POOLER_CONTAINER=ledger-ci-pooler\nLEDGER_TEST_POSTGRES_CONTAINER=%s\n' \
  "${LEDGER_TEST_POSTGRES_CONTAINER:?}" >> "${GITHUB_ENV:?}"
