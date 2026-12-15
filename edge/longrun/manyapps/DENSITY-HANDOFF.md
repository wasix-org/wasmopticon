# Edge density benchmark handoff (2026-12-14 UTC)

**Follow-up:** The [diagnostic correction](DENSITY-CORRECTION.md) contains fixed-time request scheduling, corrected VMA parsing, reruns, peaks and a PHPix 0→1→4 mapping/drain trace. Its qualified findings supersede the corresponding claims below.

**2026-12-15 update:** A file-backed local artifact fix is open as
[Edge draft PR #3118](https://github.com/wasmerio/edge/pull/3118); the
[A/B and raw results](ARTIFACT-OWNERSHIP.md) show 251 MiB lower cgroup memory
at 64 PHPix routers and 491.5 MiB lower at 16 mixed routers. Subsequent
[VM tracing](VM-COUNT-TRACE.md) found about seven PHPix VMs/router and one
shared compiled Artifact. A [guest table diagnostic](TABLE-MAX-DIAGNOSTIC.md)
isolated ~20.5 MiB anon at four routers but changes guest semantics. The
[high-rate PHPix load follow-up](PHP-BLOCKING-LOAD.md) found a larger,
configurable guest blocking-thread pool effect: at four routers and 600
requests/s each, `PHPIX_BLOCKING_THREADS_MAX=4` served all 36,000 requests
in two fresh-process runs while unset produced HTTP 503s, hundreds of
additional guest-named threads and much higher anon. This opt-in setting is
for the tested four-CPU fixture; earlier baseline rows below retain their
original unset configuration. The historical decision-status section below
predates these follow-ups.

A [read-only prepared-cache follow-up](PREPARED-CACHE-READONLY.md) measured
110.80 MiB of command-Wasm payload across the four runtime atoms and a
106.27 MiB anon drop after a memory-only cache purge. It also records
1→4→16 same-app ramps, WebC file mappings and SHA-256 timing. No command-Wasm
ownership change has been implemented pending design agreement.

## Scope, inputs and protocol

The [per-app report](EDGE-DENSITY-RESULTS.md), [heterogeneous report](HETEROGENEOUS-DENSITY-RESULTS.md), [harness](density.py), [profile helper](profile.py) and [raw results](results/2026-12-14/) are on [wasmopticon PR #6](https://github.com/wasix-org/wasmopticon/pull/6). Fixture source is wasmopticon commit `ce7bbf6d7f2dc737b5fc22df76912b30ee304d5b`; published benchmark commits are [`9aaadd5`](https://github.com/wasix-org/wasmopticon/commit/9aaadd521afc36fa70e763de78d2816988b87500) and [`380cf29`](https://github.com/wasix-org/wasmopticon/commit/380cf29). The Edge release is `v2026-12-13_3_09f7f25_dev1`, source commit [`09f7f25`](https://github.com/wasmerio/edge/tree/09f7f25be0e1d3d484cf55a31c795389a385bc9c), executable SHA-256 `3f80277a4b3a1ae277f9e75f889b1e1cee09f8ce67012fdcd64071c703663f92`, with wasmer-next pinned to [`9bfdc04`](https://github.com/wasmerio/wasmer-next/tree/9bfdc04cc6f23c48e142ccb90386a449e6b5da11). WebCs used Wasmer 8.0.0-alpha.1 (SHA-256 `62289e55b47c1e4a9c0a42a4d160ee59f21d9fec8310d054223a091ce07500a4`) and Anybuild 0.33.3. Exact WebC hashes are in the [per-app provenance](EDGE-DENSITY-RESULTS.md#provenance-and-reproduction) and [11-package manifest](results/2026-12-14/heterogeneous/fixture-manifest.json).

Host: 8 AMD EPYC vCPUs and 15.6 GiB RAM. One Edge process was pinned to CPUs 0–3 in a systemd cgroup with `memory.max=4294967296` bytes and `memory.swap.max=0`; the HTTP client ran outside that cgroup. Each router was warmed, settled eight seconds, then requested once every two seconds for 12 seconds: **six `GET /` checks per copy, 0.5 request/s per copy**. HTTP 200 and a nonempty body were required. The [four fixture sources, router environments and expected response identities](EDGE-DENSITY-RESULTS.md#what-was-measured) are checked in. Counts are verified healthy lower bounds unless a failure is specified. `memory.current` is the primary resident charge; `memory.stat` anon/file/shmem/inactive_file, smaps PSS/Private_Dirty, host threads, live instances and cgroup CPU time are in JSONL. `file` includes `shmem`; these columns must not be added.

## Same-application density and Docker comparator

The first Edge config used [2,048 instance-thread permits](../../platform.yaml.in), with rejection enabled. Existing-config trials found no material same-app gain from PHPix reported parallelism 2→1, dynamic-link cache 512→64 MiB, module cache 5 GB→256 MB, or a combined lean Fastify worker/cache trial. Changing only the thread cap to the [production value of 3,500](results/2026-12-14/tuning/admission-3500.yaml.in), still with rejection, gave the tuned results. [Exact YAML diffs](results/2026-12-14/tuning/config-diffs.patch) and [diagnostic raw runs](results/2026-12-14/tuning/) are published.

| Application | Original Edge: count / MiB | Tuned Edge: count / MiB | Tuned anon / shmem MiB | Tuned PSS / Private_Dirty MiB | Docker at matched count, incl. daemon RSS | Higher verified Docker planned ceiling |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Static Web Server 2.44 | 336 / 2,179 | **584 / 3,734** | 2,843 / 675 | 3,236 / 3,076 | 336 / 3,233 MiB | 384 / 3,684 MiB |
| Flask / Python 3.13 | 128 / 3,904 | 128 / 3,885 | 3,295 / 553 | 3,751 / 3,558 | 128 / 2,855 MiB | 144 / 3,197 MiB |
| Fastify / external Edge.js | 52 / 3,876 | 52 / 3,860 | 1,570 / 2,266 | 2,105 / 1,878 | 52 / 814 MiB | 256 / 3,607 MiB |
| PHP starter / PHPix 8.4 | 64 / 3,885 | 64 / 3,893 | 2,885 / 967 | 3,274 / 3,082 | 64 / 679 MiB | 320 / 2,914 MiB |

The [native Docker comparator](https://github.com/wasix-org/wasmopticon/pull/7) used the same checked-in source and route, 4 GiB no swap and six checks per container. Its memory sums container cgroups **plus Docker daemon RSS**, unlike Edge's node cgroup; native runtimes differ from WASIX, especially PHP's built-in server versus PHPix. Docker higher counts were planned ceilings with no observed failure, so they are not maximum capacity. At 384 static copies, tuned Edge used 2,405 MiB versus Docker's 3,684 MiB. Tuned Edge passed 584 static copies, then at 592 requested had 584/592 healthy and a log-confirmed [`InstanceThreadsExhausted` with 0/3500 permits and margin 8](results/2026-12-14/tuning/admission-overload.txt); cgroup memory was 3,793 MiB and there was no OOM. Flask, Fastify and PHPix stopped at the harness's 92% memory guard with all checks healthy; no failure threshold was measured. The [mixed four-module stress](EDGE-DENSITY-RESULTS.md#matched-count-container-comparison) passed 72 copies (18 each) at 3,806 MiB and 432/432 checks, but per-app rows are the primary comparison.

## Frozen images, heterogeneous mix and what they explain

Pinned wasmer-next [`base.rs`](https://github.com/wasmerio/wasmer-next/blob/9bfdc04cc6f23c48e142ccb90386a449e6b5da11/lib/wasix/exec/src/base.rs) freezes initialized guest linear-memory pages into a sealed `memfd:wasixv2-image`; [`lib.rs`](https://github.com/wasmerio/wasmer-next/blob/9bfdc04cc6f23c48e142ccb90386a449e6b5da11/lib/wasix/exec/src/lib.rs) does so for each new process. Each instance maps its file privately for fork COW. This is intentional behavior, not a leak from high virtual size. At 52 Fastify copies, 52 distinct image inodes had **45,662,208 allocated bytes each** (43.55 MiB), explaining nearly all 2,266 MiB cgroup shmem. At 64 PHPix copies, 64 image inodes had **15,810,560 bytes each** (15.08 MiB), explaining nearly all 967 MiB shmem. Direct Wasmer PHP had the same image size and full SHA-256 as Edge PHP, placing this allocation below Edge. [Raw profile samples](results/2026-12-14/tuning/) distinguish image charge, mapped `Pss_Shmem`, adjacent anonymous guest-memory growth and host threads. Higher `VmSize` or post-drain RSS alone has not been called a leak.

The [heterogeneous run](HETEROGENEOUS-DENSITY-RESULTS.md) deployed **11 distinct WebC SHA-256s**: two static, three Python, three PHPix and three external Edge.js applications. It then made second and fourth copies of one selected package from each class. All requests passed with zero OOM:

| Phase | Instances | Checks | Cgroup MiB | anon / shmem / file MiB | PSS / Private_Dirty MiB | Max round p95 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| One each, 11 WebCs | 11 | 66/66 | **1,806** | **1,514 / 191 / 278** | 1,870 / 1,547 | 70 ms |
| Selected packages at two copies | 15 | 90/90 | 1,978 | 1,618 / 255 / 342 | 1,987 / 1,664 | 20 ms |
| Selected packages at four copies | 23 | 138/138 | 2,287 | 1,797 / 384 / 471 | 2,188 / 1,865 | 23 ms |

Different Python packages had identical initialized-image SHA-256s; the three PHPix packages matched one another, as did the three external Edge.js packages. The two static packages differed. These files remained distinct inodes. Perfectly sharing equal sealed images would have an **optimistic steady bound of 126 MiB (7.0% of cgroup memory)** at 11 unique packages, 190 MiB (9.6%) at 15, and 318 MiB (13.9%) at 23. These are arithmetic bounds, not measured gains; a broader set of unrelated runtimes could offer less. At 11 apps, anon was **84%** of cgroup memory. The contiguous anonymous maps after the images held about 104 MiB RSS, consistent with guest-memory growth. `kernel_stack` was only 1.86 MiB and page tables 7.4 MiB; 81 additional host threads do not imply their virtual stack reservations are resident. Seven compiled modules occupied 366.6 MiB of *logical in-memory cache size*, unchanged during replica ramps, but that figure is not additive to resident memory. The four inspected runtime Wasm modules had [no Asyncify exports](results/2026-12-14/heterogeneous/asyncify.jsonl); fork requires Asyncify in the pinned [execution design](https://github.com/wasmerio/wasmer-next/blob/9bfdc04cc6f23c48e142ccb90386a449e6b5da11/docs/architecture/execution.md).

## Decision status and next evidence

**At the time of this original handoff, no wasmer-next or Edge runtime code had been changed.** The user has not approved a new image-sharing mechanism. The present evidence rules out changing only the admission cap, PHP parallelism or the tested cache caps as an answer to Fastify/PHPix resident costs. It also rules out treating mapped virtual size as resident memory and shows that perfect image interning alone cannot address most memory in the 11-app mix. Skipping image freezing for non-Asyncify modules is a separate hypothesis: initialized pages would remain anonymous, so removing shmem does **not** by itself imply an equal total-memory saving. It needs a design agreement and a controlled before/after build.

The requested anonymous-memory attribution remains **in progress**. Current grouped `smaps` and cgroup samples show anon dominance and guest-memory tails, but do not distinguish exact V8 heap, PHP/Python heaps, allocator arenas or every userspace thread stack. Next: collect address-level mapping deltas at no-app, one per class, 11 distinct and 23 copies; read available jemalloc statistics (the Edge CLI can use jemalloc), distinguish resident committed pages from reservations, and test drain/reclaim under the same cap. Check allocator/cache retention before calling a leak. If a concrete high-impact change emerges, locate its source path and smallest sibling regression test, propose its design under AGENTS.md, and only then implement or benchmark it. Both benchmark services are stopped; 116 GiB of disk was free after cleanup.
