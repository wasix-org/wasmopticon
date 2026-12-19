# Native container density comparator

This is the container companion to [the Edge density run](../EDGE-DENSITY-RESULTS.md). It starts copies of **one** application at a time. Each copy serves the same checked-in `GET /` source as its Edge fixture, then receives six requests at two-second intervals after an eight-second settle. The source branch was `wasixv2-app-suite` at `3b25142bf251eaf65a562bb7abb72c2d4ac639e8` when the recorded run was made.

| Class | Source used in both runs | Native container runtime |
| --- | --- | --- |
| SWS | [`site/`](../../../../static/static-web-server/site/) and [`sws.toml`](../../../../static/static-web-server/sws.toml) | Static Web Server 2.44.0, x86-64 musl release |
| Flask | [`main.py`](../../../../python/flask-starter-suite/src/main.py) and [`serve.py`](../../../../python/flask-starter-suite/serve.py) | Python 3.12, Flask 3.1.2 |
| Fastify | [`server.js`](../../../../javascript/fastify-edgejs/server.js) and its package lock | Node 20, Fastify 5.8.5 |
| PHPix source | [`index.php`](../../../../php/php-starter-suite/app/index.php) | PHP 8.4 built-in server |

The PHP input is `php/php-starter-suite`, **not** the similar `php/phpix-starter` fixture. The `phpix` label in the JSONL records identifies the Edge class. The check verifies the v4 greeting, version field and three-digit random value.

## Reproduce

Requires Linux with cgroup v2, systemd, a Docker daemon using the systemd cgroup driver, Python 3, curl, tar and permission to manage transient systemd slices. The scripts use `sudo -n` only when explicitly supplied in the commands below. The host must have CPUs 0–3 available. Building the native SWS image downloads the pinned release archive and checks its SHA-256; it does not compile Rust. The base image digests, Flask dependency versions and Fastify lockfile are pinned in [`prepare.sh`](prepare.sh).

```bash
DOCKER_CMD='sudo -n docker' bash edge/longrun/manyapps/container-baseline/prepare.sh
out_dir=$(mktemp -d)
for kind in sws flask fastify phpix; do
  python3 edge/longrun/manyapps/container-baseline/run.py "$kind" \
    --docker 'sudo -n docker' --systemctl 'sudo -n systemctl' \
    --out "$out_dir/$kind.jsonl"
done
```

Each class gets a new transient systemd slice with `MemoryMax=4G`, `MemorySwapMax=0`, and CPUs 0–3. Each container also has a 256 MiB no-swap limit and a 64-PID limit. The script removes its labelled containers and reverts its slice in `finally`. It stops on a failed readiness/body check, an OOM, aggregate measured memory at 92% of 4 GiB, host `MemAvailable` below 4.5 GiB, or the final configured step. Override the cumulative steps with `--steps 1,16,32` for a small smoke run. Do not run multiple copies of the benchmark simultaneously: the 4 GiB cap is per run, not shared between them.

`memory.current` is read from the containers' parent cgroup. The script adds `dockerd` RSS to this value for the stop check and report; Docker's daemon remains outside the hard-capped slice. This sum omits other Docker services outside the slice, and it can differ from host-level used memory. CPU is the container cgroup CPU-time delta divided by the request window; it excludes daemon CPU. p95 pools successful request latencies across the six rounds. The Edge report uses a different CPU window and the largest *per-round* p95, so those latency and CPU figures are descriptive rather than directly matched metrics.

## Recorded results

The [raw per-step JSONL](results/) and [machine-readable summary](results/summary.json) are from the 2026-12-14 UTC run. The published `run.py` is the portable form of its temporary predecessor, using the same source, counts, limits, settle time and request cadence. The published PHP check additionally asserts the `(v4)` greeting. One-instance smoke runs of the published form passed 6/6 checks for each class; the full ramp was not repeated for publication. All recorded steps had all instances ready, all six requests per instance pass, and zero OOM kills. Every highest count below was a **planned ceiling**, not an observed maximum capacity or failure point.

| Class | Edge reference count | Container cgroup + daemon RSS at that count | Highest verified container count | Memory there | Pooled p95 there |
| --- | ---: | ---: | ---: | ---: | ---: |
| SWS | 336 | 3,232.80 MiB | 384 | 3,684.47 MiB | 17.70 ms |
| Flask | 128 | 2,854.59 MiB | 144 | 3,197.40 MiB | 15.38 ms |
| Fastify | 52 | 813.96 MiB | 256 | 3,606.92 MiB | 27.32 ms |
| PHP source | 64 | 678.40 MiB | 320 | 2,917.43 MiB | 19.29 ms |

The Edge run uses WASIX SWS, Python 3.13, external Edge.js and PHPix. This run uses native SWS, Python 3.12, Node 20 and PHP's built-in server. Packaging, memory accounting and server models differ, so count ratios do not isolate virtualization overhead. The earlier mixed-workload container sample is secondary to these matched-source, per-class results.
