# Running the suite on a local Wasmer Edge node

The `edge` lane of [`wasix-suite.py`](../wasix-suite.py) serves each fixture
from a single local `edge run --dev` node instead of `wasmer run`. Every
`test.sh` stays unchanged: the lane sets `WASMER_BIN` to
[`wasmer-edge`](wasmer-edge), a shim that turns the fixture's
`wasmer run --publish 127.0.0.1:$PORT:...` into an Edge `HttpRouter` and
serves `127.0.0.1:$PORT` with [`hostproxy.py`](hostproxy.py), which forwards
to Edge with the router's `Host`. These files were written by an AI agent
(Claude) under the direction of the repository owner.

| File | Role |
| --- | --- |
| `platform.yaml.in` | Single-node `--dev` config. Comments list each difference from Edge's `platform_config_local.yaml` |
| `node.sh` | `start`/`stop`/`restart`/`status` of the node; writes `$EDGE_STATE/node.json` |
| `stage.py` | Links every case's `package.webc` and offline-registry WebCs into `$EDGE_STATE/webc`, writes app.yaml-derived routers to `$EDGE_STATE/routers`, and `index.json` |
| `wasmer-edge` | The `WASMER_BIN` shim. Non-server runs pass through to `$WASMER_V2` |
| `hostproxy.py` | HTTP/1.1 Host-rewriting proxy (keep-alive, chunked, raw after Upgrade, streamed responses) |
| `smoke.py` | Stage 1: one `GET /` per staged router |

## Run

```sh
export EDGE_BIN=/path/to/edge EDGE_STATE=$N/edge-state
python3 edge/stage.py --clean --registry-dir "$REGISTRY_DIR"   # after any rebuild
edge/node.sh restart                                          # Edge reads WebCs only at startup
./wasix-suite.py --edge edge/wasmer-edge --v2 "$WASMER_V2" \
    --registry-dir "$REGISTRY_DIR" --filter static/ --output .suite/edge
edge/node.sh stop
```

Router names are `<case>-edge-<attempt>`, with the domain
`<name>.edge.localhost`. The shim writes the router it upserted and the
request and instance ids it saw to `$WASMER_DIR/edge-router.json` and
`edge-shim.log` next to the test log, and echoes node-log lines for the
router's instances (guest stdout and stderr) to the test's server log.

Mapping from `wasmer run` to the router:

- `--env` becomes `capabilities.wasi.env_vars`, on top of app.yaml `env`.
  Values that point at `127.0.0.1`/`localhost` (other than bind addresses)
  are rewritten to `$EDGE_HOST_ALIAS` (default `10.0.2.2`), because inside an
  Edge guest loopback is the guest's own.
- `--entrypoint` becomes `spawn.command`; trailing arguments become
  `cli_args`.
- `--volume`, `--mapdir` and `--dir` become Edge shared volumes whose
  `<volumes.local.path>/<id>/data` is a symlink to the host directory, so
  both sides see the same files.
- On SIGTERM the proxy deletes the router. (A purge request would be served by a fresh instance.) The test's instance idles out after `reuse_last_instance_ttl_secs`.

`wasix-suite.toml` keys for this lane: `edge_skip = "<reason>"` and
`edge_timeout = <seconds>`.

## Verified behaviour (stage 0, Edge `deps/wasmer-next-edge` 5837aab91)

- [V] `edge run --dev` starts with cgroups `best_effort` and no delegated
  cgroup root: it logs a warning and disables runtime cgroup management.
- [V] Config validation needs at least one `auth.token_public_keys` entry even
  with `--insecure-skip-auth`; `node.sh` generates a throwaway key pair.
- [V] `<ns>--<name>@<version>.webc` file names in `webc_directories` override
  the package identity; the router resolves `wasmopticon/<slug>@0.0.0-s<sha8>`.
- [V] The `Host` header must equal the router domain.
- [V] With `expose_detailed_errors: true` the response carries
  `x-edge-instance-id`, `x-edge-engine`, `x-edge-instance-started-at`,
  `x-edge-instance-age-seconds` and `x-edge-instance-package-source`. The
  request id header is `x-wasmer-request-id`.
- [V] `edge api confdb entity-upsert` works against `--insecure-skip-auth`
  with any token; `edge api workload ...` also needs `EDGE_NODEAPI_SERVER`
  (`-S`).
- [V] `edge api workload instance-list --json` returns instances.
  `edge api request-info` returns `null` logs on a `--dev` node (no request
  log store).
- [V] static-website: the body hash `1711fc26…9141`, the 206 range response
  and `Content-Range: bytes 4096-8191/7087241` match `test.sh`, both through
  a fixture-dir router and through a router the shim upserted at runtime.
- [S] WebC directories are read once at startup
  (`crates/edge/src/omni/builder.rs`), so restage means restart.

## Build Edge with jemalloc

Build a local Edge with `cargo build --release -p edge-cli --features jemalloc`,
as production does (`CARGO_FEATURES_RELEASE` in edge's devopx). Without the
feature, edge-cli uses glibc malloc, whose per-thread arenas keep the large
short-lived allocations made per Python spawn and per request. Measured on
edge#3076 5837aab91 with python/flask-starter-suite (spawn, request, purge; one
live instance):

| Allocator | Node anon memory | At 0 instances |
| --- | --- | --- |
| glibc | +35–41 MB per cycle (616 → 1104 MB in 15 cycles) | 1080 MB |
| jemalloc | flat (589 → 600 MB in 100 cycles) | 512 MB, fixed-size caches |

On glibc the node reached 9.7 GB during a full suite run and was OOM-killed.
