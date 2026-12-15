#!/usr/bin/env bash
# B17 (AI agent, Claude): shared DB containers for the many-app soak (manyapps.py rewrites the routers to these ports).
#   dbs.sh up     create/start mariadb :18301, postgres :18302, redis :18303 (idempotent), then check
#   dbs.sh check  health gate: every container running and every user/db the routers use accepts a query; exit 1 otherwise
#   dbs.sh down   remove them
set -u
D="sudo -n /usr/bin/docker"
MARIADB=mariadb@sha256:5e73baf8179b29f115101bb102763a47a017361f3e9792daccba6646c3ab1532
POSTGRES=postgres@sha256:58b1ad1807d86ca43d0e37fded9f0a899a7ab8763fa9576a63059a52de223e1b
REDIS=redis:7.4-alpine
P=wasmopticon-manyapps
# user password database, as in the stage-2 routers' env
MARIA_USERS="fixture:fixture-password:fixture laravel:fixture-db:laravel wordpress:fixture-db:wordpress django:fixture-db:django"
PG_DBS="todos todos_pg"
TODO_SQL=$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)/javascript/todo-postgres/drizzle/0000_create_todos.sql

running() { [[ $($D inspect -f '{{.State.Running}}' "$1" 2>/dev/null) == true ]]; }

up() {
  if ! running $P-mariadb; then
    $D rm -f $P-mariadb >/dev/null 2>&1
    sql="" ; for u in $MARIA_USERS; do IFS=: read -r user pw db <<<"$u"
      sql+="CREATE DATABASE IF NOT EXISTS \`$db\`; CREATE USER IF NOT EXISTS '$user'@'%' IDENTIFIED BY '$pw'; GRANT ALL ON \`$db\`.* TO '$user'@'%'; "; done
    init=$(mktemp -d); echo "$sql" > $init/10-users.sql; chmod -R a+rX $init
    $D run -d --pull=never --name $P-mariadb --memory 1g --memory-swap 1g --restart unless-stopped -p 127.0.0.1:18301:3306 \
      -v $init:/docker-entrypoint-initdb.d:ro -e MARIADB_ROOT_PASSWORD=fixture-root $MARIADB >/dev/null
  fi
  if ! running $P-postgres; then
    $D rm -f $P-postgres >/dev/null 2>&1
    $D run -d --pull=never --name $P-postgres --memory 512m --memory-swap 512m --restart unless-stopped -p 127.0.0.1:18302:5432 \
      -e POSTGRES_PASSWORD=postgres -e POSTGRES_DB=todos $POSTGRES >/dev/null
  fi
  if ! running $P-redis; then
    $D rm -f $P-redis >/dev/null 2>&1
    $D run -d --pull=never --name $P-redis --memory 256m --memory-swap 256m --restart unless-stopped -p 127.0.0.1:18303:6379 $REDIS >/dev/null
  fi
  for i in $(seq 1 90); do
    $D exec $P-postgres pg_isready -h 127.0.0.1 -U postgres >/dev/null 2>&1 && \
    $D exec $P-mariadb healthcheck.sh --connect --innodb_initialized >/dev/null 2>&1 && break; sleep 1; done
  for db in $PG_DBS; do
    $D exec $P-postgres psql -XAt -U postgres -tc "SELECT 1 FROM pg_database WHERE datname='$db'" | grep -q 1 || \
      $D exec $P-postgres psql -XAt -U postgres -c "CREATE DATABASE $db" >/dev/null
  done
  # todo-postgres reads its todos table on /: apply the fixture's drizzle migration (what its `migrate` entrypoint runs)
  $D exec -i $P-postgres psql -XAt -v ON_ERROR_STOP=1 -U postgres -d todos -c "SELECT 1 FROM todos LIMIT 1" >/dev/null 2>&1 || \
    $D exec -i $P-postgres psql -XAt -v ON_ERROR_STOP=1 -U postgres -d todos < $TODO_SQL >/dev/null
  check
}

check() {
  local bad=0
  for c in mariadb postgres redis; do running $P-$c || { echo "DB-GATE FAIL: $P-$c not running"; bad=1; }; done
  if (( !bad )); then
    for u in $MARIA_USERS; do IFS=: read -r user pw db <<<"$u"
      [[ $($D exec $P-mariadb mariadb --protocol=TCP -h 127.0.0.1 -u "$user" -p"$pw" -D "$db" -N -e 'SELECT 1' 2>/dev/null) == 1 ]] \
        || { echo "DB-GATE FAIL: mariadb $user@$db"; bad=1; }; done
    for db in $PG_DBS; do
      [[ $($D exec -e PGPASSWORD=postgres $P-postgres psql -XAt -h 127.0.0.1 -U postgres -d $db -c 'SELECT 1' 2>/dev/null) == 1 ]] \
        || { echo "DB-GATE FAIL: postgres $db"; bad=1; }; done
    [[ $($D exec $P-postgres psql -XAt -U postgres -d todos -c "SELECT to_regclass('public.todos') IS NOT NULL" 2>/dev/null) == t ]] \
      || { echo "DB-GATE FAIL: postgres todos.todos table missing (todo-postgres migration)"; bad=1; }
    [[ $($D exec $P-redis redis-cli ping 2>/dev/null) == PONG ]] || { echo "DB-GATE FAIL: redis ping"; bad=1; }
    for port in 18301 18302 18303; do
      timeout 3 bash -c "</dev/tcp/127.0.0.1/$port" 2>/dev/null || { echo "DB-GATE FAIL: host port $port"; bad=1; }; done
  fi
  (( bad )) && return 1
  echo "DB-GATE OK: mariadb($MARIA_USERS) postgres($PG_DBS) redis"
}

case ${1:-} in
  up) up ;; check) check ;; down) $D rm -f $P-mariadb $P-postgres $P-redis ;;
  *) echo "usage: $0 up|check|down" >&2; exit 2 ;;
esac
