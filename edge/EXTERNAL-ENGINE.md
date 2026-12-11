# External Edge.js engine on Edge: run report

Written by an AI agent (Claude) under the direction of the repository owner.

On 2026-12-03, dashboard.wasmer.wtf (Astro SSR, ESM, Anybuild `edgejs_engine = "external"`) returned 500 on every path after
edge#3076 moved napi to V8 15.9. The guest `wasmer/edgejs@0.2.5` exits at startup with
`Error: Module is already linked` (`ERR_VM_MODULE_ALREADY_LINKED`, `ModuleJob.syncLink`). Until then no
wasmopticon fixture had exercised that engine, because every `javascript/*/Anybuild` file pins
`edgejs_engine = "quickjs"`. The edge lane now runs a `<case>:external` row next to each QuickJS control row;
see [README.md](README.md#edgejs-engines).

## Run (2026-12-03, `--filter javascript/`, both engines, one node per binary)

| Binary | What it is | sha256 |
| --- | --- | --- |
| `v2026-11-27_0_cca827a_dev1` | last dev release before edge#3076 | `0f1c09e7…` |
| `6c1b3958` | local jemalloc build of edge#3076 head 5837aab91 | `6c1b3958…` |
| `v2026-12-02_1_688fa86_dev1` | dev1 release, the same as edge `main` 688fa86 | `ba07e3a8…` |

`wasmer/edgejs@0.2.5` sha256 `7f956b23…`, the same as Edge CI's pin. QuickJS is `wasmer/edgejs-quickjs@0.2.5`.

| Case | QuickJS (all three) | external on cca827a | external on 6c1b3958 | external on 688fa86 |
| --- | --- | --- | --- | --- |
| astro-ssr-edgejs | pass | pass | **fail** | **fail** |
| elysia-edgejs | pass | pass | **fail** | **fail** |
| h3-edgejs | pass | pass | **fail** | **fail** |
| hono-edgejs | pass | pass | **fail** | **fail** |
| mcp-edgejs | pass | pass | **fail** | **fail** |
| next-ssr-edgejs | pass | pass | **fail** | **fail** |
| nitro-edgejs | pass | pass | **fail** | **fail** |
| react-router-edgejs | pass | pass | **fail** | **fail** |
| remix-ssr-edgejs | pass | pass | **fail** | **fail** |
| solidstart-edgejs | pass | pass | **fail** | **fail** |
| sveltekit-edgejs | pass | pass | **fail** | **fail** |
| tanstack-start-edgejs | pass | pass | **fail** | **fail** |
| websocket-edgejs | pass | pass | **fail** | **fail** |
| fastify, koa, nestjs, node-http, outbound-fetch, react-stream, redis-worker | pass | pass | pass | pass |
| cron-edgejs, worker-threads-edgejs | edge_skip | edge_skip | edge_skip | edge_skip |
| mariadb-edgejs, postgresql-edgejs, todo-postgres | not measured | not measured | not measured | not measured |

- Every **fail** is the same: the guest exits 1 on `ERR_VM_MODULE_ALREADY_LINKED` before it listens, and Edge answers
  500 `x-edge-request-outcome: workload_failure`. These are the ESM apps; the CommonJS apps pass on every binary.
- The three database cases failed on every binary and on both engines because the pinned MariaDB and Postgres images
  had been removed from the host, so they say nothing about the engine.
- astro's test.sh asserts on Edge that the first gateway response is 200, and prints the outcome header and the guest's
  error lines when it is not.

Evidence (not in git): `$N/evidence/edge-suite/external/<binary>/g1..g4/results.{md,json}`, node logs and RSS samples.
