# Edge density of four representative applications (2026-12-14 UTC)

## What was measured

One `edge run --dev` node served copies of one application at a time, then a secondary mixed set. Each copy had a distinct `HttpRouter` domain but shared its class's WebC bytes. This measures live-instance density for repeated identical applications, not a population of hundreds of unique modules. The Docker comparator should use the **same checked-in source** and `GET /` route for each row below, while reporting its own packaging and memory accounting separately.

| Class | Checked-in source and configuration | Edge package | Request and expected response |
| --- | --- | --- | --- |
| Rust/static | [`static/static-web-server/site/`](../../../static/static-web-server/site/) and [`Anybuild`](../../../static/static-web-server/Anybuild); SWS 2.44 | `static/static-web-server/.suite/package.webc` | `GET /`; HTTP 200, [index.html](../../../static/static-web-server/site/index.html) (374 bytes). |
| Python | [`python/flask-starter-suite/src/main.py`](../../../python/flask-starter-suite/src/main.py) and [`Anybuild`](../../../python/flask-starter-suite/Anybuild); Python 3.13.20, Flask 3.1.2; Edge env `HOST=0.0.0.0`, `PORT=8080`, `PYTHONPATH=/app:/opt/venv/lib/python3.13/site-packages`, `PYTHONDONTWRITEBYTECODE=1` | `python/flask-starter-suite/.anybuild/suite/package.webc` | `GET /`; HTTP 200, `Hello, from Flask in Wasmer Edge 🚀` (37 bytes). |
| Node class | [`javascript/fastify-edgejs/server.js`](../../../javascript/fastify-edgejs/server.js), [`package-lock.json`](../../../javascript/fastify-edgejs/package-lock.json), and [`Anybuild`](../../../javascript/fastify-edgejs/Anybuild); Fastify 5; external `wasmer/edgejs@0.2.5`, with the fixture's QuickJS package derived by `edge/stage.py` | `wasmopticon/javascript-fastify-edgejs-external@0.0.0-s77d89426` | `GET /`; HTTP 200, `Hello from Fastify on Wasmer Edge` (33 bytes). |
| PHP | [`php/php-starter-suite/app/index.php`](../../../php/php-starter-suite/app/index.php) and [`Anybuild`](../../../php/php-starter-suite/Anybuild); PHPix 8.4, `PHPIX_PHP_THREADS=1` | `php/php-starter-suite/.anybuild/suite/package.webc` | `GET /`; HTTP 200 and nonempty output containing `PHP code tester Sandbox Online`. The page includes a random number. |

The actual density gate for **every** app was HTTP 200 plus a nonempty body; the known response above identifies the application but the probe did not assert exact body bytes on every request. It warmed all routers, waited 8 seconds, then sent one request per router every 2 seconds for 12 seconds: six rounds, 0.5 request/s per router. The client was outside the capped cgroup. Memory and CPU come from the node's systemd cgroup; RSS/PSS and thread count come from `/proc`; live instance count comes from the Edge API. Warmup and the health rounds are recorded in [raw JSONL](results/2026-12-14/).

The host had 8 AMD EPYC vCPUs and 15.6 GiB RAM. Edge was pinned to CPUs 0–3, `MemoryMax=4294967296` bytes, `MemorySwapMax=0`. The [node config](../../platform.yaml.in) has `instance_threads_max: 2048`, thread rejection enabled, `module_cache.memory.max_size: 5gb`, and last-instance reuse TTL 60 seconds. Node cgroup management was best effort; the outer systemd memory cap was enforced. Tests used a fresh Edge process per class and for the mixed run, while retaining the compiler cache on disk. A few finer steps continued on the same live process. The harness stops after a settled sample exceeds 92% of the 4 GiB cap, an OOM, or failed health checks.

| Workload | Healthy live instances | Settled cgroup memory | anon / shmem | Edge PSS | Edge threads | Checks | Largest round p95 | Mean CPU cores, last step |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Static Web Server (Rust) | 336 | 2,179 MiB | 1,675 / 389 MiB | 1,968 MiB | 2,395 | 2,016/2,016 | 31 ms | 0.66 |
| Flask / Python 3.13 | 128 | 3,904 MiB | 3,310 / 553 MiB | 3,768 MiB | 448 | 768/768 | 30 ms | 0.68 |
| Fastify / external Edge.js (Node class) | 52 | 3,876 MiB | 1,584 / 2,266 MiB | 2,118 MiB | 251 | 312/312 | 47 ms | 0.43 |
| PHP starter / PHPix 8.4 | 64 | 3,885 MiB | 2,877 / 967 MiB | 3,266 MiB | 639 | 384/384 | 42 ms | 0.59 |

The CPU figure is the cgroup CPU-time delta divided by elapsed time between the last two samples; it includes warming and settling, so it is not a pure steady-state throughput number. The p95 is the largest of the six request-round p95 values, not the p95 pooled across all requests. Each count is a demonstrated healthy lower bound. Node, Python, and PHP runs stopped at the 92% guard, not at a failed request or OOM.

### Matched-count container comparison

The companion Docker run used the same checked-in app sources and `GET /` routes, a 4 GiB no-swap cap, and six checks per container at 0.5 request/s after settling. Its memory number includes container cgroups **plus Docker daemon RSS**, whereas Edge's number is its node cgroup `memory.current`; these are distinct accounting methods. Its native runtimes also differ from WASIX, especially native PHP's built-in server versus PHPix.

| Application | Matched copies | Edge memory | Docker memory, including daemon RSS | Higher verified Docker count (planned ceiling) |
| --- | ---: | ---: | ---: | ---: |
| Static Web Server | 336 | 2,179 MiB | 3,233 MiB | 384 at 3,684 MiB |
| Flask | 128 | 3,904 MiB | 2,855 MiB | 144 at 3,197 MiB |
| Fastify | 52 | 3,876 MiB | 814 MiB | 256 at 3,607 MiB |
| PHP source | 64 | 3,885 MiB | 679 MiB | 320 at 2,914 MiB |

All matched-count container checks passed; the higher Docker counts are verified planned ceilings, not failure thresholds. At 336 SWS copies, Edge's measured memory is 1,054 MiB lower. The largest gaps in the other direction are Fastify (3,062 MiB) and PHP (3,206 MiB). For Fastify at 52 instances, Edge's `memory.stat` records **1,660,715,008 B anon**, **2,378,543,104 B file**, of which **2,376,138,752 B is shmem**; `inactive_file` is only **2,400,256 B**. For PHPix at 64 instances it records **3,016,454,144 B anon**, **1,015,930,880 B file**, of which **1,013,972,992 B is shmem**; `inactive_file` is **1,957,888 B**. These resident charges, rather than VmSize, drive the Edge memory gap. The benchmark does not identify which internal allocations create them, and it does not establish a leak. Different engines and server models prevent treating these figures as pure virtualization overhead.

**Secondary mixed stress:** 18 copies of each class (72 total) passed 432/432 checks at 3,806 MiB cgroup memory, 2,616 MiB anon, 1,155 MiB shmem, Edge PSS 3,127 MiB, 470 threads, maximum round p95 28 ms, and 0.57 mean CPU cores in the final step. It stopped at the memory guard. This four-module mixture is not a representative distribution of deployed applications.

Static was limited by admission before RAM. A fresh run passed 336/336 for all six health rounds at 2,284,457,984 bytes (53% of cap). At 344 requested routers, each round passed 342/344; the other two returned HTTP 503. A separate 384-router attempt stabilized at 343 live instances and 343/384 healthy requests. At 344 the cgroup used 2,366,226,432 bytes, with no OOM. The node log states `instance spawn rejected due to overload` and the response outcome was `Overloaded`.

This is the **intended shared instance-thread admission guard**, not RAM exhaustion. The benchmark's local config enables `instance_threads_rejection_enabled` and caps the pool at 2,048. At the pinned Edge commit, [`check_spawn_capacities`](https://github.com/wasmerio/edge/blob/09f7f25be0e1d3d484cf55a31c795389a385bc9c/crates/runtime/src/instance/manager.rs#L1236) calls [`check_instance_thread_capacity`](https://github.com/wasmerio/edge/blob/09f7f25be0e1d3d484cf55a31c795389a385bc9c/crates/runtime/src/instance/admission.rs#L425), which rejects new spawns when fewer than eight pool permits remain. The local and dev configs deliberately set 2,048 and enable rejection; [production config](https://github.com/wasmerio/edge/blob/09f7f25be0e1d3d484cf55a31c795389a385bc9c/infra/clusters/prod/platform_config.yaml#L134) uses 3,500 and retains the guard. Increasing the configured pool size is a capacity choice with thread and memory consequences, not a runtime correctness fix. The exact maximum between 336 and 343 healthy static routers was not resolved.

A repeat using the published harness reproduced 342/344 healthy responses. At the failure, the [node's Prometheus gauges](results/2026-12-14/overload-threads.prom) read `edge_instance_threads_active 2044` and `edge_instance_threads_config_max 2048`: only **four** permits were free, below the required margin of eight. The [repeat's raw samples](results/2026-12-14/overload-verified.jsonl) show 2,291,802,112 bytes cgroup memory, 342 live instances, and zero OOM kills. This directly identifies the rejection mechanism.

## Resident memory and cache checkpoint

Virtual size is not a density measure here: the no-app Edge process had about **103 GiB VmSize** but only **102 MiB cgroup memory**, **228 MiB PSS**, and **98 MiB Private_Dirty**. Large virtual mappings do not themselves establish resident cost. The [checkpoint samples](results/2026-12-14/checkpoint.jsonl) distinguish virtual mappings, resident pages and cache state:

| Checkpoint | Live instances | Cgroup memory | anon / file / inactive_file | Private_Dirty | In-memory module cache |
| --- | ---: | ---: | ---: | ---: | ---: |
| idle | 0 | 102 MiB | 98 / 0 / 0 MiB | 98 MiB | 0 modules, 0 B |
| one SWS | 1 | 153 MiB | 148 / 1.2 / 0.05 MiB | 148 MiB | 1 module, 15.4 MiB |
| two copies of same SWS | 2 | 159 MiB | 152 / 2.4 / 0.06 MiB | 153 MiB | 1 module, 15.4 MiB |
| plus distinct Flask package | 3 | 359 MiB | 346 / 6.7 / 0.07 MiB | 349 MiB | 3 modules, 74.5 MiB |
| 130 s without requests, zero instances | 0 | 410 MiB | 405 / 0.1 / 0.07 MiB | 405 MiB | 3 modules, 74.5 MiB |
| purge in-memory module cache | 0 | 393 MiB | 388 / 0.1 / 0.07 MiB | 388 MiB | 0 modules, 0 B |
| wait another 60 s | 0 | 393 MiB | 388 / 0.1 / 0.07 MiB | 388 MiB | 0 modules, 0 B |
| controlled `memory.reclaim` attempt | 0 | 188 MiB | 183 / 0 / 0 MiB | 183 MiB | 0 modules, 0 B |

The local disk compiler cache stayed at six modules / 354.1 MiB throughout. The second identical SWS copy added resident cost without adding a cached module; the distinct Flask workload added two cached modules. In the high-density runs, `memory.stat file` was almost entirely `shmem` (for example 2,266 MiB at 52 Fastify instances), while `inactive_file` was small. The internal source of that shmem was not isolated.

The `memory.reclaim` write requested 64 MiB and returned an I/O error, **after** cgroup memory fell from 393 to 188 MiB and Private_Dirty from 388 to 183 MiB; a second attempt changed little. This is consistent with a large part of the zero-instance resident state being reclaimable under pressure, though the failed write does not quantify exactly which pages it reclaimed. No leak is claimed from VmSize, RSS, or the post-drain cgroup figure.

In separate longer runs, zero-instance Node and PHP states were 803 and 1,626 MB respectively, and a node restart reset memory to 107 MB; see [drain/restart](results/2026-12-14/drain-restart.jsonl) and [PHP drain/purge](results/2026-12-14/php-drain-purge.jsonl). Those runs did not apply memory pressure.

## Provenance and reproduction

- Suite: `wasix-org/wasmopticon` [PR #6](https://github.com/wasix-org/wasmopticon/pull/6), branch `wasixv2-app-suite`, source commit `ce7bbf6d7f2dc737b5fc22df76912b30ee304d5b`.
- Edge: private release `v2026-12-13_3_09f7f25_dev1`, commit `09f7f25be0e1d3d484cf55a31c795389a385bc9c`, executable SHA-256 `3f80277a4b3a1ae277f9e75f889b1e1cee09f8ce67012fdcd64071c703663f92`.
- Wasmer package builder: `wasmer 8.0.0-alpha.1`, executable SHA-256 `62289e55b47c1e4a9c0a42a4d160ee59f21d9fec8310d054223a091ce07500a4`. Anybuild 0.33.3, executable SHA-256 `30c5edb9e309bb74adeddaf912ac1b3d3ec2cfbdccf37237de7fab5ab84a32ac`.
- Fixture WebC SHA-256: static `1901246e798b19fe1ca2c274b2e44e88c5cb50abeada3fcb064863894eb932e2`; Flask `ebf69bca7e42481901104aa99ad35ebba244c4933c3a9cfc5a0b65b829b88a53`; Fastify QuickJS source `4822feee46f880e5c0fba6d1f6baa194f5fef96a1bd3850926552aece888f6d8`; derived external Fastify `77d894264333086490ccce6a9da73209a2b7854f63fba57644e91ec55472e0d2`; PHP `4ca285603fdeca8466b33cbf7a90eb0657ab2032c13a4853a3c37282ddfef892`.
- [density.py](density.py) is the published form of the measurement harness; the [raw records](results/2026-12-14/) were made with its temporary predecessor, which used the same warm, settle, request and sample protocol. The published form additionally records VmSize, Private_Dirty and module-cache stats. The [machine-readable summary](results/2026-12-14/summary.json) extracts the measured counts and samples. The [checkpoint script](density_checkpoint.py) records the same/distinct module experiment. Both scripts pass `python3 -m py_compile`; a one-static-router run of the published harness passed 6/6 health checks.

Build the four fixtures with their checked-in `build.sh` scripts and pinned tools. Stage them with `edge/stage.py --state "$EDGE_STATE" --filter static/static-web-server --filter python/flask-starter-suite --filter javascript/fastify-edgejs --filter php/php-starter-suite --registry-dir "$REGISTRY_DIR" --wasmer "$WASMER_V2"`. Start `edge/node.sh` with `EDGE_BIN`, `EDGE_STATE`, `EDGE_PORT_BASE=12000`, `EDGE_MEMORY_MAX=4G`, `EDGE_CPUS=0-3`. Run `DENSITY_STEPS=1,16,32,48,64 DENSITY_OUT=/path/to/results python3 edge/longrun/manyapps/density.py php php`; change the tag, steps, and class (`static`, `python`, `node`, `php`) for each fresh-node run. For mixed load pass all four classes. The script's routers are copied from `stage.py`'s generated YAML. The local node was stopped after measurement.

These are short loopback tests on one development node. They do not measure production cluster scheduling, long soaks, many unique application modules, DB-backed PHP, or a full throughput knee. The Docker comparator differs in runtime and packaging even when source and route match; count ratios require these caveats.
