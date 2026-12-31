#!/usr/bin/env bash
# A throwaway Redis that accepts only TLS and requires a password, with a server
# certificate signed by a private CA: what tests/redis_tls.rs connects to.
#
#   tests/redis-tls.sh start DIR   make the certificates in DIR, start the server
#                                  and print the test's environment, one
#                                  NAME=value a line
#   tests/redis-tls.sh stop        remove the server
#
# From rs/:
#
#   env $(crates/f2z-ai/tests/redis-tls.sh start "$(mktemp -d)") \
#     cargo test -p f2z-ai --test redis_tls
#   crates/f2z-ai/tests/redis-tls.sh stop
#
# The certificate names 127.0.0.1 and nothing else, as a managed Redis reached by
# address does. Needs docker and OpenSSL 3. Everything is generated per run.
set -euo pipefail

# Another port is another server, so two checkouts can each run one.
PORT=${F2Z_AI_TEST_REDIS_TLS_PORT:-6390}
NAME=f2z-ai-redis-tls-$PORT
# The image .github/workflows/rs.yml pins for the plain service.
IMAGE=redis@sha256:e7723ff73d963f5cc6d9c4643ea3d989527a402a319239054e9472a7fb9219a2

quietly() { # run a command, showing what it wrote to stderr only if it fails
  "$@" 2> "$dir/stderr.log" || { cat "$dir/stderr.log" >&2; exit 1; }
}

ca() { # ca NAME: a self-signed CA, DIR/NAME.pem and DIR/NAME.key
  quietly openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj "/CN=f2z-ai test $1" \
    -addext "basicConstraints=critical,CA:TRUE" -addext "keyUsage=critical,keyCertSign" \
    -keyout "$dir/$1.key" -out "$dir/$1.pem"
}

start() {
  dir=$1
  mkdir -p "$dir"
  dir=$(cd "$dir" && pwd)
  ca ca
  ca other-ca
  quietly openssl req -newkey rsa:2048 -nodes -subj "/CN=f2z-ai test redis" \
    -keyout "$dir/server.key" -out "$dir/server.csr"
  printf 'subjectAltName=IP:127.0.0.1\nextendedKeyUsage=serverAuth\n' > "$dir/server.ext"
  quietly openssl x509 -req -in "$dir/server.csr" -days 2 -extfile "$dir/server.ext" \
    -CA "$dir/ca.pem" -CAkey "$dir/ca.key" -CAcreateserial -out "$dir/server.pem"
  # The container's own user reads these, and it is not the user who made them.
  chmod 755 "$dir"
  chmod 644 "$dir/server.key" "$dir/server.pem" "$dir/ca.pem"
  # A URL-reserved character, because the URL has to carry it percent-encoded.
  password="$(openssl rand -hex 16)/"
  # Created, then started: a name already taken fails before this owns anything,
  # and a port already taken leaves a container that this has to remove.
  docker create --name "$NAME" --publish "127.0.0.1:$PORT:6379" \
    --volume "$dir:/tls:ro" "$IMAGE" redis-server --port 0 --tls-port 6379 \
    --tls-cert-file /tls/server.pem --tls-key-file /tls/server.key \
    --tls-ca-cert-file /tls/ca.pem --tls-auth-clients no \
    --requirepass "$password" > /dev/null
  docker start "$NAME" > /dev/null || { docker rm --force "$NAME" > /dev/null; exit 1; }
  for _ in $(seq 1 30); do
    if docker exec --env "REDISCLI_AUTH=$password" "$NAME" \
      redis-cli --tls --cacert /tls/ca.pem -h 127.0.0.1 ping 2>/dev/null | grep -q PONG; then
      echo "F2Z_AI_TEST_REDIS_TLS_URL=rediss://:${password%/}%2F@127.0.0.1:$PORT/1"
      echo "F2Z_AI_TEST_REDIS_TLS_DIR=$dir"
      return
    fi
    sleep 1
  done
  docker logs "$NAME" >&2
  docker rm --force "$NAME" > /dev/null
  echo "the TLS Redis did not answer within 30 seconds" >&2
  exit 1
}

case "${1:-}" in
  start) start "${2:?usage: redis-tls.sh start DIR}" ;;
  stop) docker rm --force "$NAME" > /dev/null ;;
  *) echo "usage: redis-tls.sh start DIR | stop" >&2; exit 2 ;;
esac
