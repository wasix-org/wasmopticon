#!/usr/bin/env bash
# Start, stop or inspect the single local Edge node used by the edge lane.
#
#   EDGE_BIN=/path/to/edge edge/node.sh start|stop|restart|status
#
# Environment (defaults in brackets):
#   EDGE_BIN       edge binary (required for start)
#   EDGE_STATE     [$N/edge-state] staged WebCs, routers, node.json
#   EDGE_DATA      [$EDGE_STATE/data] Edge --data-dir (confdb, compiler_cache)
#   EDGE_LOGS      [$N/evidence/edge-suite/node] node logs (zstd on stop)
#   EDGE_CPUS      optional CPU list for the node (e.g. 0-3)
#   EDGE_RUST_LOG  [info,edge_runtime=debug,edge_gw=debug,edge_proxy=debug]
#   EDGE_LOCK_HELD set to 1 when the caller already holds the node lock
#   EDGE_MEMORY_MAX [6G] memory cap of the node's systemd unit (wasmopticon-edge-<base>)
#   MIN_FREE_GB    [10] refuse to start below this much free space on /
set -euo pipefail

here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
N=${N:-/var/lib/semantic.home-semantic/node}
state=${EDGE_STATE:-$N/edge-state}
data=${EDGE_DATA:-$state/data}
logs=${EDGE_LOGS:-$N/evidence/edge-suite/node}
# EDGE_PORT_BASE (default 9000) moves every node port: http +80, https +443,
# ssh +22, dns +53, node API http +50 and gRPC +51. A second node uses its
# own EDGE_STATE and a base of 10000, and gets its own node lock.
base=${EDGE_PORT_BASE:-9000}
lock=/tmp/wasmopticon-edge-$(id -u).lock
[[ $base == 9000 ]] || lock=/tmp/wasmopticon-edge-$(id -u)-$base.lock
http_port=$((base + 80))
mkdir -p "$state" "$data" "$logs"

with_lock() {
    if [[ ${EDGE_LOCK_HELD:-} == 1 ]]; then "$@"; return; fi
    exec 8>"$lock"
    flock -x 8
    printf '%s pid=%s %s\n' "$(date -Is)" "$$" "node.sh $*" >"$state/lock-holder"
    "$@"
}

pid() { [[ -f $state/node.pid ]] && kill -0 "$(cat "$state/node.pid")" 2>/dev/null && cat "$state/node.pid"; }

free_gb() { df -BG --output=avail / | tail -1 | tr -dc 0-9; }

start() {
    if p=$(pid); then echo "node already running (pid $p)"; return 0; fi
    : "${EDGE_BIN:?Set EDGE_BIN to the edge binary}"
    (( $(free_gb) >= ${MIN_FREE_GB:-10} )) || { echo "refusing to start: less than ${MIN_FREE_GB:-10} GB free on /" >&2; exit 1; }
    [[ -f $state/auth.pub ]] || {
        openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 -out "$state/auth.key" 2>/dev/null
        openssl pkey -in "$state/auth.key" -pubout -out "$state/auth.pub"
    }
    python3 - "${EDGE_CONFIG_TEMPLATE:-$here/platform.yaml.in}" "$state" "$data" >"$state/platform.yaml" <<'PY'
import sys
template, state, data = sys.argv[1:]
key = "".join("      " + line for line in open(f"{state}/auth.pub"))
print(open(template).read().replace("@AUTH_KEY@\n", key).replace("@STATE@", state).replace("@DATA@", data), end="")
PY
    log=$logs/node-$(date +%Y%m%dT%H%M%S).log
    ln -sfn "$log" "$state/node.log"
    # Run the node as a transient, memory-capped systemd service: a runaway node
    # is OOM-killed alone (not the host session), and the node outlives the
    # shell, session or unit that started it.
    local unit=wasmopticon-edge-$base affinity=() malloc_env=()
    [[ -n ${EDGE_CPUS:-} ]] && affinity=(-p CPUAffinity="${EDGE_CPUS//,/ }")
    [[ -n ${EDGE_MALLOC_CONF:-} ]] && malloc_env=(-E "_RJEM_MALLOC_CONF=$EDGE_MALLOC_CONF")
    sudo -n systemctl reset-failed "$unit" 2>/dev/null || true
    rm -f "$state/node.pid"
    sudo -n systemd-run -q --unit="$unit" --uid="$(id -u)" --gid="$(id -g)" \
        -p MemoryMax="${EDGE_MEMORY_MAX:-6G}" -p MemorySwapMax=0 "${affinity[@]}" \
        -p WorkingDirectory="$data" -p StandardOutput=append:"$log" -p StandardError=append:"$log" \
        -E PATH="$PATH" -E HOME="$HOME" "${malloc_env[@]}" \
        -E RUST_LOG="${EDGE_RUST_LOG:-info,edge_runtime=debug,edge_gw=debug,edge_proxy=debug}" \
        "$EDGE_BIN" run --dev --data-dir "$data" -c "$state/platform.yaml" \
        --insecure-skip-auth --http-port "$http_port" --https-port $((base + 443)) \
        --ssh-port $((base + 22)) --dns-port $((base + 53)) \
        --api-http-port $((base + 50)) --api-grpc-port $((base + 51))
    systemctl show -p MainPID --value "$unit" >"$state/node.pid"
    local started=$SECONDS
    until curl -q --noproxy '*' -s -o /dev/null --max-time 1 "http://127.0.0.1:$http_port/"; do
        if ! pid >/dev/null; then echo "edge exited during startup; see $log" >&2; tail -30 "$log" >&2; exit 1; fi
        (( SECONDS - started < 120 )) || { echo "edge not listening after 120 s; see $log" >&2; exit 1; }
        sleep 0.2
    done
    local edge_rev wasmer_rev
    edge_rev=$(git -C "${EDGE_SRC:-$N/dev/edge}" rev-parse HEAD 2>/dev/null || echo unknown)
    wasmer_rev=$(grep -A3 'name = "wasmer-wasix"' "${EDGE_SRC:-$N/dev/edge}/Cargo.lock" 2>/dev/null | grep -o '#[0-9a-f]*' | head -1 | tr -d '#' || true)
    python3 - "$state" "$EDGE_BIN" "$log" "$http_port" "$edge_rev" "${wasmer_rev:-unknown}" "$(cat "$state/node.pid")" "$((SECONDS - started))" "$base" <<'PY'
import hashlib, json, sys, time
state, binary, log, port, edge_rev, wasmer_rev, pid, startup, base = sys.argv[1:]
base = int(base)
with open(binary, "rb") as handle:
    digest = hashlib.file_digest(handle, "sha256").hexdigest()
json.dump({"pid": int(pid), "edge_bin": binary, "edge_bin_sha256": digest, "edge_rev": edge_rev,
           "wasmer_next_rev": wasmer_rev, "log": log, "http_port": int(port), "grpc_port": base + 51,
           "api_http_port": base + 50, "started_at": time.time(), "startup_s": int(startup)},
          open(f"{state}/node.json", "w"), indent=2)
json.dump({"EDGE_NODEAPI_ENDPOINT": f"http://127.0.0.1:{base + 51}", "EDGE_NODEAPI_TOKEN": "local-insecure", "EDGE_NODEAPI_SERVER": "127.0.0.1"},
          open(f"{state}/api.env.json", "w"))
PY
    echo "edge node up (pid $(cat "$state/node.pid"), http :$http_port, log $log)"
}

stop() {
    local p
    if p=$(pid); then
        kill -TERM "$p"
        for _ in $(seq 1 150); do kill -0 "$p" 2>/dev/null || break; sleep 0.2; done
        kill -KILL "$p" 2>/dev/null || true
        echo "edge node stopped (pid $p)"
    fi
    sudo -n systemctl stop "wasmopticon-edge-$base" 2>/dev/null || true
    rm -f "$state/node.pid"
    # Compress this node's finished log (other nodes may share $logs).
    local last
    last=$(readlink "$state/node.log" 2>/dev/null) && [[ -f $last ]] && zstd -q --rm -f "$last" || true
}

restart() { stop; start; }

case ${1:-status} in
    start) with_lock start ;;
    stop) with_lock stop ;;
    restart) with_lock restart ;;
    status) if p=$(pid); then echo "running pid $p"; cat "$state/node.json"; else echo stopped; exit 3; fi ;;
    *) echo "usage: $0 start|stop|restart|status" >&2; exit 2 ;;
esac
