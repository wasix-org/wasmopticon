#!/usr/bin/env bash
# Run a long-run driver detached in a memory-capped transient systemd unit (AI-written).
#   edge/longrun/run.sh <name> <driver.py> [args...]
# Output: $N/evidence/edge-suite/longrun/<name>.log. Unit: lr-<name>. Poll the log; stop with
#   sudo -n systemctl stop lr-<name>
set -euo pipefail
here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
N=${N:-/var/lib/semantic.home-semantic/node}
name=$1; shift
out=$N/evidence/edge-suite/longrun
mkdir -p "$out"
(( $(df -BG --output=avail / | tail -1 | tr -dc 0-9) >= 10 )) || { echo "less than 10 GB free" >&2; exit 1; }
sudo -n systemctl reset-failed "lr-$name" 2>/dev/null || true
exec sudo -n systemd-run --unit="lr-$name" -q --uid="$(id -u)" --gid="$(id -g)" -p MemoryMax="${LR_MEMORY_MAX:-2G}" \
    --working-directory="$here" env PATH="$PATH" HOME="$HOME" N="$N" LOCK="${LOCK:-/tmp/wasix-expansion-perf-$(id -u).lock}" \
    PYTHONUNBUFFERED=1 sh -c 'exec "$@" >>"$0" 2>&1' "$out/$name.log" python3 "$@"
