# Command Wasm preparation: read-only measurement

2026-12-15. This measures the existing prepared-image cache before any command-Wasm ownership change. It supplements [ARTIFACT-OWNERSHIP.md](ARTIFACT-OWNERSHIP.md); Edge PR [#3118](https://github.com/wasmerio/edge/pull/3118) already supplies the file-backed compiled-artifact loader. No runtime source was changed for this measurement.

## Setup and exact inputs

Edge binary SHA-256 `6df19dd52b359a44092074038132270007b856a71ad2efbc302da1f4f0426e14` is the locally built file-backed candidate from Edge commit `f017e255b87553ef4ab4335ff8b1acf430f98fd7`, based on `09f7f25be0e1d3d484cf55a31c795389a385bc9c`. Wasmer alpha1 CLI SHA-256 `62289e55b47c1e4a9c0a42a4d160ee59f21d9fec8310d054223a091ce07500a4` unpacked the exact staged WebCs. Node: CPUs 0–3 by affinity, systemd `MemoryMax=4294967296`, `MemorySwapMax=0`, memory module-cache max 5 GB, default prepared-cache 10-minute idle expiry and 256 MB capacity. Warm filesystem artifact cache was retained between fresh node starts. PHPix had the opt-in four-CPU `PHPIX_BLOCKING_THREADS_MAX=4` setting.

| Runtime atom | Bytes | SHA-256 |
| --- | ---: | --- |
| Static Web Server | 4,753,463 | `82f2a4e4bdfa225121e4dddf8c09b218fa761802a26465568e7b0ac045e3dbf4` |
| Python 3.13.20 | 18,086,812 | `3fc48792e8f667333a6397fd9ce6961a5a76cd69160c5af6af074a32c0baf3f4` |
| External Edge.js | 56,106,344 | `97248a38f8690cb072a26b7bad320cd6230859a0db3340ef466aa6076188626a` |
| PHPix 0.3.1 | 37,237,109 | `ae01ddb1b8a3d740f4813359ec0e44ab63421c57179d17ac5498cbcfbd7dc44a` |

The binary command atoms total **116,183,728 bytes = 110.80 MiB**. Edge's existing [`prepare_for_compile`](https://github.com/wasmerio/edge/blob/f017e255b87553ef4ab4335ff8b1acf430f98fd7/crates/runtime/src/module_loader/machine.rs#L17) calls `wat::parse_bytes`, then `.into_owned()`. For these already-binary atoms the parser borrows the input, so this allocates an owned copy. The [`PreparedImageCache`](https://github.com/wasmerio/edge/blob/f017e255b87553ef4ab4335ff8b1acf430f98fd7/crates/runtime/src/module_cache/prepared.rs#L112) keeps that copy per live image identity. Thus 110.80 MiB is the exact *payload-size ceiling* for eliminating these four copies, before allocator overhead, residency, and cache eviction. It is not a measured density improvement.

`/proc/$PID/smaps` showed the source WebCs mapped from `data/webc_cache/*.bin`, with `Private_Dirty=0` for each mapped file. At one live instance per class, their WebC mapping RSS was about 6.0 MiB static, 50.0 MiB Python, 58.0 MiB Edge.js, and 36.0 MiB PHPix. These file-backed source pages are distinct from the anonymous prepared copies; some may be charged to another cgroup because the files were warmed before this node started.

## Same-app ramps

Each class used a fresh Edge process with warm disk artifacts, one identical app copied 1→4→16 times, an 8-second settle and six open-loop identity checks at 0.5 request/s per app after each step. The initial request to each newly added router is listed below; at 4 and 16 routers the new requests run concurrently, so these times also include concurrency effects. All 126/126 scheduled health checks per class passed; maximum client queue delay was 6 ms, no cgroup OOM. The compiled-memory cache count stayed at one entry for static, PHPix, Edge.js and two for Python, including across replicas. There is no direct prepared-cache hit counter; shared source identity, unchanged compiled count, and source behavior support reuse.

| Class | First request, 1 router | New request median, 4 routers | New request median, 16 routers | Settled anon, 1 / 4 / 16 MiB | Compiled cache logical size |
| --- | ---: | ---: | ---: | ---: | ---: |
| Static | 105 ms | 11 ms | 26 ms | 115 / 126 / 198 | 1.1 MiB |
| Python | 666 ms | 406 ms | 1,189 ms | 162 / 231 / 519 | 6.7 MiB |
| Edge.js Fastify | 675 ms | 247 ms | 907 ms | 285 / 365 / 676 | 46.4 MiB |
| PHPix | 461 ms | 42 ms | 115 ms | 202 / 306 / 757 | 18.0 MiB |

The [raw ramps](results/2026-12-15/prepared-cache/) include every response, health check, cgroup sample and cache-stat response. These endpoint timings are not compiler-only latency measurements; they include HTTP, guest startup, and concurrent work. The slopes remain dominated by per-instance costs rather than the once-per-module preparation copy.

## Resident preparation bound and hash cost

With one router of each class loaded, the memory cache reported five compiled entries and 72.2 MiB logical size. A **memory-only** module-cache purge returned success. One second later cgroup `anon` and process smaps `Private_Dirty` each fell **106.27 MiB**, cgroup `memory.current` fell 105.78 MiB, and `file` and `shmem` did not change; the reduction persisted at 5 and 20 seconds. The source copy total is 110.80 MiB, only 4.54 MiB higher. This is strong evidence that the prepared inputs are substantially resident. The purge also removes compiled memory-cache references; live instances may retain compiled modules, but the experiment does not isolate those references perfectly. A later refill sample is in the raw data; it is **not** a clean reverse experiment because some idle routers retired during the interval and fresh instances were created.

OpenSSL-backed Python `hashlib.sha256` over preloaded atoms, 30 measured repetitions on CPU affinity 0–3, had median costs of **1.80 ms static, 6.88 ms Python, 21.31 ms Edge.js, 14.23 ms PHPix** in a sequential loop. Four concurrent hashing threads gave similar per-atom medians. These approximate the cost of one full SHA-256 pass over each atom; they are not Edge compiler-pool timings and do not include allocation, preprocessing, or artifact lookup. [Raw timing samples](results/2026-12-15/prepared-cache/hash-benchmark.json) preserve every repetition.

## Decision relevance

For this four-runtime mix, a direct owner-backed binary fast path could avoid at most the 110.80 MiB prepared payload while keeping the mmap-backed WebC owner live. It must preserve WAT parsing, command hash/engine selection, cache invalidation when an owner dies, and existing transformed-image behavior. The measured cache-purge reduction suggests a real resident opportunity. The same-app ramps show the gain is primarily per distinct runtime atom; they do not justify a claim of improved per-instance slope or startup latency. A source change and matched A/B remain gated on design agreement.
