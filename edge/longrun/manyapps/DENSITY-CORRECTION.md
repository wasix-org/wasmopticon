# Edge density diagnostic correction (2026-12-14 UTC)

**Allocator follow-up:** [Bounded PHPix allocation-stack probes and a zero-decay A/B](ALLOCATOR-TRACE.md) narrow retention after drain but do not identify a safe runtime fix.

This corrects the [initial density report](EDGE-DENSITY-RESULTS.md) and [handoff](DENSITY-HANDOFF.md) following the [independent review](ASTRA-DENSITY-REVIEW.md). The measured artifact is the same Edge `v2026-12-13_3_09f7f25_dev1` binary (SHA-256 `3f80277a4b3a1ae277f9e75f889b1e1cee09f8ce67012fdcd64071c703663f92`), with [3,500 instance-thread config](results/2026-12-14/tuning/admission-3500.yaml.in), four CPUs, 4,294,967,296-byte cgroup `memory.max` and zero swap. The node retained its local disk compiler cache between fresh processes; node `memory.current` includes the Edge process and its cgroup charges. The client was outside the cgroup. The runs below are one fresh Edge process per row group, sequential phases within a process; they are diagnostic reruns, not three randomized trials or a maximum-capacity claim.

## Harness correction and validation

[`profile.py`](profile.py) now accepts all four-character VMA permission combinations and records address, offset, device, inode, pathname, permissions and per-VMA counters. Its mapping RSS sum exactly equals `smaps_rollup` RSS at all four heterogeneous checkpoints and all PHPix checkpoints. At Fastify 52, the sum differed by 11,656 KiB (0.5% of `smaps_rollup`), consistent with the separate reads racing changing mappings; the samples are not atomic. The prior coarse groups should not be used to assign a named allocator owner.

[`density.py`](density.py) and [`heterogeneous.py`](heterogeneous.py) now submit six rounds on absolute two-second deadlines without waiting for prior responses. They record dispatch offset and per-request client queue delay; the current code adds queue delay to end-to-end latency. The completed reruns below were captured during this correction: their published phase `p95_s` values **exclude** queue time unless stated, so the listed maximum queue delay provides a conservative upper bound on the corresponding end-to-end p95. The PHP starter page contains a random number, so its identity check uses the stable `PHP code tester Sandbox Online` marker; other checked routes compare the response hash with their warmed response. The second heterogeneous run passed these identity checks. The first heterogeneous rerun used only HTTP 200 and a nonempty body and is omitted from the table. The protocol is still a low-rate warm-residency health gate, six `GET /` requests per router at scheduled 0.5 request/s; it is not throughput capacity or a latency SLO test.

| Fresh-process run / phase | Live routers; checks | Settled cgroup MiB | anon / shmem MiB | Cgroup `memory.peak` MiB | Max client queue | Max round p95, queue excluded |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Fastify 1 | 1; 6/6 | 518 | 469 / 44 | 529 | 0.4 ms | 4 ms |
| Fastify 16 | 16; 96/96 | 1,588 | 879 / 697 | 1,599 | 10 ms | 22 ms |
| **Fastify 52** | **52; 312/312** | **4,018** | **1,768 / 2,266** | **4,077** | **44 ms** | **78 ms** |
| PHPix 1 | 1; 6/6 | 465 | 444 / 15 | 466 | 0.5 ms | 4 ms |
| PHPix 16 | 16; 96/96 | 1,273 | 1,017 / 242 | 1,274 | 10 ms | 16 ms |
| **PHPix 64** | **64; 384/384** | **3,883** | **2,875 / 967** | **3,883** | **55 ms** | **35 ms** |

All six dispatch offsets in each phase were within 0.3 ms of 0, 2, 4, 6, 8 and 10 seconds. `memory.events` had zero `oom_kill` and `high`, and cgroup PSI `some`/`full` totals were zero in these samples. **Fastify's observed 4,077 MiB peak was only 19 MiB below the 4,096 MiB cap**; its earlier [3,860 MiB settled result](results/2026-12-14/tuning/tuned-node.jsonl) is a separate run and must not be averaged into a capacity estimate. Fastify shmem stayed at 2,266 MiB while anon varied by about 198 MiB between these 52-copy runs. PHPix's corrected 3,883 MiB settled result is close to the prior 3,893 MiB. Raw [Fastify](results/2026-12-14/correction/openloop-node.jsonl) and [PHPix](results/2026-12-14/correction/openloop-php.jsonl) JSONL contain config, warm response identities, health, cgroup/PSI/peak, cache and full VMA samples.

The identity-checked [heterogeneous rerun](results/2026-12-14/correction/openloop-heterogeneous.jsonl) used the same 11 WebCs and selected replicas as the [original heterogeneity report](HETEROGENEOUS-DENSITY-RESULTS.md):

| Phase | Checks | Settled cgroup MiB | anon / shmem MiB | Peak MiB | Max client queue | Max round p95, queue excluded |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 11 distinct WebCs | 66/66 | 1,699 | 1,496 / 191 | 1,724 | 117 ms | 129 ms |
| 15, with selected second copies | 90/90 | 1,913 | 1,644 / 255 | 1,921 | 10 ms | 26 ms |
| 23, with selected fourth copies | 138/138 | 2,190 | 1,790 / 384 | 2,217 | 16 ms | 23 ms |

The 11-app run is about 107 MiB below the original 1,806 MiB sample with the same WebCs. This shows run/cache/lifecycle variability and does not change the main finding that anon is the dominant 11-app cgroup charge. Docker comparator caveats and exact package provenance remain in the [handoff](DENSITY-HANDOFF.md). These reruns do not match Docker's accounting boundary or prove a service-capacity ratio.

## Anonymous mappings and the smaller PHPix trace

At 11 distinct apps, unnamed anonymous VMAs held 1,483 MiB RSS, versus 1,496 MiB cgroup anon. About 1,353 MiB was writable anonymous RSS and 120 MiB executable anonymous RSS. The image-adjacent writable guest-memory ranges held about 104 MiB. The remaining anonymous RSS is **not assigned** to V8, PHP/Python heaps, module/package copies, or allocator retention by a VMA name. Kernel thread stacks and page tables are small in the cgroup; virtual thread-stack reservations are not resident cost.

A separate fresh-node [PHPix 0→1→4 run](results/2026-12-14/correction/openloop-php-1-4.jsonl) used the same cap and route. An attached [`strace` of `mmap`, `mprotect`, `munmap`, `mremap`, `brk` and clone calls](results/2026-12-14/correction/php-1-4-syscalls.log) captured 1,092 lines / 104 KiB, so tracing was not blocked. It is a small diagnostic run; tracing affects timings. Cgroup memory was **102.5→460.1→619.9 MiB**, anon **98.3→439.0→552.5 MiB**, and shmem **0→15.1→60.4 MiB**. All 30 checks passed with corrected end-to-end p95 at most 14.6 ms.

Each of the four sealed PHPix image VMAs covered 16.12 MiB of address space and had about 3.27 MiB mapped RSS; its immediately adjacent writable anonymous range covered 154–156 MiB and had 16.14–22.72 MiB resident. An approximately 8 GiB `---p` reservation followed each range. The four adjacent ranges had 71.2 MiB RSS in total. Thus the 1→4 anon increase of 113.5 MiB includes **48.9 MiB** in those guest-linear-memory tails (16.3 MiB per added copy); roughly **64.6 MiB** of the increase lies elsewhere. The tails can be identified as part of the linear-memory address layout, **not specifically as PHP heap pages**. The trace contained 79 `MAP_STACK` allocations reserving 422.6 MiB across transient and surviving threads; ranges still present at the four-copy snapshot held only about **1.24 MiB RSS**. Stack reservation is therefore not the explanation for the 64.6 MiB residual. It may include live host/runtime metadata, allocator arenas or other guest-adjacent structures; allocation stacks or allocator statistics are needed to distinguish them. This release's jemalloc reported `config.stats: false` and `config.prof: false`, so it cannot directly provide those totals or allocation stack samples.

Deleting the four test routers left zero live instances and zero image shmem, but cgroup memory was **541.3 MiB immediately** and **534.5 MiB after 60 seconds**, versus 102.5 MiB idle before the run. Purging only the in-memory compiled-module cache reduced it to **499.0 MiB**; the on-disk cache was retained. [Drain](results/2026-12-14/correction/drained-profile.json), [60-second](results/2026-12-14/correction/drained-60s-profile.json) and [post-purge](results/2026-12-14/correction/post-purge-profile.json) VMA/cgroup samples are published. The 396.5 MiB post-purge excess needs pressure and allocation-lifetime tests before any leak claim. No Edge or wasmer-next runtime source was changed, and there is no evidence yet for a safe high-impact runtime fix.
