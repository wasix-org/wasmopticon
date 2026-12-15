# Edge density of four representative applications (2026-12-14 UTC)

**Correction:** [Open-loop health reruns, full VMA parsing and PHPix drain tracing](DENSITY-CORRECTION.md) supersede this report's request-rate and anonymous-mapping attribution claims. The original measurements remain as raw historical observations.

For distinct package identities rather than many copies of one package, see the [11-WebC heterogeneous follow-up](HETEROGENEOUS-DENSITY-RESULTS.md).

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

The [companion Docker comparator (PR #7)](https://github.com/wasix-org/wasmopticon/pull/7) used the same checked-in app sources and `GET /` routes, a 4 GiB no-swap cap, and six checks per container at 0.5 request/s after settling. Its PHP source is this report's `php/php-starter-suite/app/index.php`, including its v4 greeting. Its memory number includes container cgroups **plus Docker daemon RSS**, whereas Edge's number is its node cgroup `memory.current`; these are distinct accounting methods. Its native runtimes also differ from WASIX, especially native PHP's built-in server versus PHPix.

| Application | Matched copies | Edge memory | Docker memory, including daemon RSS | Higher verified Docker count (planned ceiling) |
| --- | ---: | ---: | ---: | ---: |
| Static Web Server | 336 | 2,179 MiB | 3,233 MiB | 384 at 3,684 MiB |
| Flask | 128 | 3,904 MiB | 2,855 MiB | 144 at 3,197 MiB |
| Fastify | 52 | 3,876 MiB | 814 MiB | 256 at 3,607 MiB |
| PHP source | 64 | 3,885 MiB | 679 MiB | 320 at 2,914 MiB |

All matched-count container checks passed; the higher Docker counts are verified planned ceilings, not failure thresholds. At 336 SWS copies, Edge's measured memory is 1,054 MiB lower. The largest gaps in the other direction are Fastify (3,062 MiB) and PHP (3,206 MiB). For Fastify at 52 instances, Edge's `memory.stat` records **1,660,715,008 B anon**, **2,378,543,104 B file**, of which **2,376,138,752 B is shmem**; `inactive_file` is only **2,400,256 B**. For PHPix at 64 instances it records **3,016,454,144 B anon**, **1,015,930,880 B file**, of which **1,013,972,992 B is shmem**; `inactive_file` is **1,957,888 B**. These resident charges, rather than VmSize, drive the Edge memory gap. The image memfd source of almost all shmem is identified in the [profile below](#fastify-and-phpix-memory-attribution); there is no leak claim. Different engines and server models prevent treating these figures as pure virtualization overhead.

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

The local disk compiler cache stayed at six modules / 354.1 MiB throughout. The second identical SWS copy added resident cost without adding a cached module; the distinct Flask workload added two cached modules. In the high-density runs, `memory.stat file` was almost entirely `shmem` (for example 2,266 MiB at 52 Fastify instances), while `inactive_file` was small. The [later profile](#fastify-and-phpix-memory-attribution) identifies the per-process image files that account for it.

The `memory.reclaim` write requested 64 MiB and returned an I/O error, **after** cgroup memory fell from 393 to 188 MiB and Private_Dirty from 388 to 183 MiB; a second attempt changed little. This is consistent with a large part of the zero-instance resident state being reclaimable under pressure, though the failed write does not quantify exactly which pages it reclaimed. No leak is claimed from VmSize, RSS, or the post-drain cgroup figure.

In separate longer runs, zero-instance Node and PHP states were 803 and 1,626 MB respectively, and a node restart reset memory to 107 MB; see [drain/restart](results/2026-12-14/drain-restart.jsonl) and [PHP drain/purge](results/2026-12-14/php-drain-purge.jsonl). Those runs did not apply memory pressure.

## Existing-config tuning under the same cap

Each trial restarted the same Edge binary in a fresh 4 GiB, no-swap systemd service pinned to CPUs 0–3. The four application packages and the 8-second settle plus six `GET /` rounds at 0.5 request/s per copy stayed the same. The [exact template diffs](results/2026-12-14/tuning/config-diffs.patch) and [full templates](results/2026-12-14/tuning/) make the changes reproducible. The baseline was `edge/platform.yaml.in`. Small diagnostics tried these existing knobs before the full rerun:

| Trial | Diagnostic result | Decision |
| --- | --- | --- |
| PHPix `default_thread_parallelism: 2 → 1` | At 48 copies, 3,050 MiB and 492 threads, versus baseline 3,041 MiB and 491 threads; all requests healthy | No material saving; retain 2. |
| PHPix dynamic-link preparation cache `dylink_max_size: 512 MiB → 64 MiB` | At 16 copies, 1,353 MiB versus a profiled baseline 1,348 MiB; both had 241.8 MiB shmem | No material saving; retain default. |
| PHPix in-memory module cache `max_size: 5 GB → 256 MB` | At 16 copies, 1,351 MiB; same 241.8 MiB shmem and one 116.9 MiB cached module | No material saving for repeated copies; retain 5 GB. |
| Fastify combined lean trial: parallelism 1, minimum thread pool 4, two Tokio workers, 256 MB module cache, 3,500 maximum threads | At 16 copies, 1,573 MiB and 106 threads versus baseline 1,567 MiB and 108 threads; same 697.2 MiB shmem | No density gain; retain original settings except admission maximum. |
| Static admission maximum `2,048 → 3,500` | 584/584 healthy at 3,734 MiB; 592 requested yielded 584/592 healthy, with explicit thread-pool overload | Use 3,500, the production value, with rejection still enabled. |

The 60-second last-instance reuse TTL is longer than the two-second request interval, so lowering it to ten seconds would not remove a live instance during this protocol; it would affect idle retention, not this steady density. The available Edge binary is Cranelift-only, so an engine change would require another binary. Lowering a guest memory limit would change admission or guest behavior and does not remove the initialized image pages already measured. The [diagnostic JSONL files](results/2026-12-14/tuning/) include all health rounds, memory samples, cache counts and CPU time.

The full rerun used only [`instance_threads_max: 3500`](results/2026-12-14/tuning/admission-3500.yaml.in) as a change from the original node config. No app behavior, isolation setting, reuse TTL, memory limit, or admission guard was removed. All final-count health rounds passed and `memory.events` recorded zero OOM kills. CPU is the cgroup CPU-time delta between the last two samples, including warmup and settle; p95 is the largest of the six rounds at the final count.

| Workload | Original healthy count / MiB | Tuned healthy count / MiB | Tuned anon / shmem MiB | Tuned PSS / Private_Dirty MiB | Host threads | Final checks; max p95 | Mean CPU cores, final step | Stop reason |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| Static Web Server | 336 / 2,179 | **584 / 3,734** | 2,843 / 675 | 3,236 / 3,076 | 4,129 | 3,504/3,504; 56 ms | 1.08 | Next step 592 hit thread admission at 3,793 MiB. |
| Flask | 128 / 3,904 | 128 / 3,885 | 3,295 / 553 | 3,751 / 3,558 | 432 | 768/768; 38 ms | 1.52 | 92% harness memory guard. |
| Fastify / external Edge.js | 52 / 3,876 | 52 / 3,860 | 1,570 / 2,266 | 2,105 / 1,878 | 252 | 312/312; 72 ms | 0.26 | 92% harness memory guard. |
| PHPix | 64 / 3,885 | 64 / 3,893 | 2,885 / 967 | 3,274 / 3,082 | 639 | 384/384; 55 ms | 0.95 | 92% harness memory guard. |

The tuned Static Web Server run passed 384/384 at 2,405 MiB, versus the companion Docker run's 384/384 at 3,684 MiB, using the memory-accounting and runtime caveats above. Its [592-copy failure record](results/2026-12-14/tuning/tuned-static.jsonl) has zero successful warmups for the eight new routers and then 584/592 health checks. The [node log excerpt](results/2026-12-14/tuning/admission-overload.txt) says `InstanceThreadsExhausted { margin: 8, available: 0, max: 3500 }`; 3,793 MiB was charged and there was no OOM. Thus 584 is the highest verified healthy count in this ramp and admission is the measured next-step limit. The other three counts are healthy lower bounds stopped by the harness guard, not measured failure thresholds.

### Fastify and PHPix memory attribution

The [profile helper](profile.py) records `memory.stat` anon/file/shmem/inactive_file, `smaps_rollup` PSS and Private_Dirty, grouped mappings from `smaps`, allocated blocks of distinct memfd inodes, the anonymous mapping immediately after each guest image, and thread names. Raw [Fastify](results/2026-12-14/tuning/node-profile.jsonl) and [PHPix](results/2026-12-14/tuning/php-profile.jsonl) 1/4/16-copy profiles, plus the 16/52 and 16/64 samples in the tuned JSONL, support the marginal figures below. Each pair of counts used the same live process and packages.

| Workload, count interval | Cgroup memory increment per copy | anon increment per copy | shmem increment per copy | Adjacent guest-memory anonymous RSS per copy | Host threads increment per copy |
| --- | ---: | ---: | ---: | ---: | ---: |
| Fastify, 16 → 52 | 63.0 MiB | 19.1 MiB | **43.6 MiB** | 3.6 MiB | 4.0 |
| PHPix, 16 → 64 | 52.7 MiB | 37.1 MiB | **15.1 MiB** | 16.3 MiB | 9.2 |

The source of the shmem charge is concrete. At 52 Fastify copies, `/proc/$PID/fd` had 52 distinct `memfd:wasixv2-image` inodes, each with **45,662,208 allocated bytes** (43.55 MiB), for 2,374,434,816 bytes total; cgroup shmem was 2,376,138,752 bytes. At 64 PHPix copies, 64 such inodes each had **15,810,560 allocated bytes** (15.08 MiB), for 1,011,875,840 bytes total; cgroup shmem was 1,013,972,992 bytes. Eight small `wasixv2-shm` memfds per copy account for only 32 KiB of allocated blocks per copy. At those final counts, Edge `Pss_Shmem` was only 308 MiB for Fastify and 197 MiB for PHPix: the cgroup charges the allocated tmpfs image pages even when few are currently mapped into the process's RSS. `inactive_file` was only 1.6 and 1.9 MiB, respectively. Neither large virtual mappings nor idle RSS explain this charged cost.

The [pinned wasmer-next `base.rs`](https://github.com/wasmerio/wasmer-next/blob/9bfdc04cc6f23c48e142ccb90386a449e6b5da11/lib/wasix/exec/src/base.rs) writes initialized linear-memory pages into a sealed memfd and maps them privately for fork copy-on-write; [`lib.rs`](https://github.com/wasmerio/wasmer-next/blob/9bfdc04cc6f23c48e142ccb90386a449e6b5da11/lib/wasix/exec/src/lib.rs) calls that freeze for each new process image. This is intentional fork support. Four separately allocated Fastify image files had different inodes but identical SHA-256 `6b692abc…ea4745baf7`; four PHPix files similarly matched `7b14d9a8…53fda`. The first four hashes and inodes are in each tuned sample. A direct `wasmer 8.0.0-alpha.1 run` of the same PHP WebC, using the fixture's [v2 test command](../../../php/php-starter-suite/test.sh), also had one 15,810,560-byte image file with the **same full PHP image hash**; its [profile](results/2026-12-14/tuning/direct-php.json) and [startup log](results/2026-12-14/tuning/direct-php.log) are saved. The direct process's overall memory is not comparable to Edge because its launcher and command options differ; its matching image establishes that this allocation occurs below Edge.

The adjacent anonymous mappings are consistent with grown guest linear memory and explain about 3.6 MiB of Fastify's and 16.3 MiB of PHPix's marginal anon cost. The remaining marginal anon is host runtime, guest thread stacks and other allocations combined; `/proc` does not distinguish an exact V8 heap or PHP heap total here. Fastify had one `wasixv2-napi` lane and one virtual-network host thread per copy; PHPix had one virtual-network host thread and roughly eight to nine named instance threads per copy. The external Edge.js path activates V8, but these measurements do not assign all residual anon to V8. Content sharing of identical sealed images is a possible runtime optimization under design review; no density gain from it is claimed here.

## Provenance and reproduction

- Suite: `wasix-org/wasmopticon` [PR #6](https://github.com/wasix-org/wasmopticon/pull/6), branch `wasixv2-app-suite`, source commit `ce7bbf6d7f2dc737b5fc22df76912b30ee304d5b`.
- Edge: private release `v2026-12-13_3_09f7f25_dev1`, commit `09f7f25be0e1d3d484cf55a31c795389a385bc9c`, executable SHA-256 `3f80277a4b3a1ae277f9e75f889b1e1cee09f8ce67012fdcd64071c703663f92`.
- Edge's lockfile pins `wasmer-next` commit `9bfdc04cc6f23c48e142ccb90386a449e6b5da11` for the frozen image implementation profiled above.
- Wasmer package builder: `wasmer 8.0.0-alpha.1`, executable SHA-256 `62289e55b47c1e4a9c0a42a4d160ee59f21d9fec8310d054223a091ce07500a4`. Anybuild 0.33.3, executable SHA-256 `30c5edb9e309bb74adeddaf912ac1b3d3ec2cfbdccf37237de7fab5ab84a32ac`.
- Fixture WebC SHA-256: static `1901246e798b19fe1ca2c274b2e44e88c5cb50abeada3fcb064863894eb932e2`; Flask `ebf69bca7e42481901104aa99ad35ebba244c4933c3a9cfc5a0b65b829b88a53`; Fastify QuickJS source `4822feee46f880e5c0fba6d1f6baa194f5fef96a1bd3850926552aece888f6d8`; derived external Fastify `77d894264333086490ccce6a9da73209a2b7854f63fba57644e91ec55472e0d2`; PHP `4ca285603fdeca8466b33cbf7a90eb0657ab2032c13a4853a3c37282ddfef892`.
- [density.py](density.py) is the published measurement harness; the first [raw records](results/2026-12-14/) were made with its temporary predecessor, which used the same warm, settle, request and sample protocol. The [tuning JSONL](results/2026-12-14/tuning/) was made with the published harness and its optional `DENSITY_PROFILE=1` capture. The [machine-readable summary](results/2026-12-14/summary.json) extracts the first measured counts and samples. The [checkpoint script](density_checkpoint.py) records the same/distinct module experiment. The scripts pass `python3 -m py_compile`; a one-static-router run of the published harness passed 6/6 health checks.

Build the four fixtures with their checked-in `build.sh` scripts and pinned tools. Stage them with `edge/stage.py --state "$EDGE_STATE" --filter static/static-web-server --filter python/flask-starter-suite --filter javascript/fastify-edgejs --filter php/php-starter-suite --registry-dir "$REGISTRY_DIR" --wasmer "$WASMER_V2"`. Start `edge/node.sh` with `EDGE_BIN`, `EDGE_STATE`, `EDGE_PORT_BASE=12000`, `EDGE_MEMORY_MAX=4G`, `EDGE_CPUS=0-3`. For the tuned run also set `EDGE_CONFIG_TEMPLATE` to the [3,500-thread template](results/2026-12-14/tuning/admission-3500.yaml.in). Run `DENSITY_PROFILE=1 DENSITY_STEPS=1,16,32,48,64 DENSITY_OUT=/path/to/results python3 edge/longrun/manyapps/density.py php php`; change the tag, steps, and class (`static`, `python`, `node`, `php`) for each fresh-node run. For mixed load pass all four classes. The script's routers are copied from `stage.py`'s generated YAML. The local node was stopped after measurement.

For the four-CPU PHPix **throughput-tuned** variant, set `DENSITY_PHP_BLOCKING_THREADS_MAX=4` before running `density.py`; the [opt-in config](results/2026-12-14/tuning/phpix-4cpu.env) exports it. The [matched load report](PHP-BLOCKING-LOAD.md) documents the resulting memory, throughput, latency and error changes. Leave it unset to reproduce the original PHPix baseline above. This setting caps PHPix guest blocking threads for this fixture; another PHP workload or CPU budget requires separate validation.

These are short loopback tests on one development node. They do not measure production cluster scheduling, long soaks, many unique application modules, DB-backed PHP, or a full throughput knee. The Docker comparator differs in runtime and packaging even when source and route match; count ratios require these caveats.
