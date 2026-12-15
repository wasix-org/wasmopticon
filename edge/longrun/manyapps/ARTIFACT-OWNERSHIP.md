# Edge compiled-artifact ownership follow-up (2026-12-14 UTC)

This follows the [PHPix heap profile](JEMALLOC-PROFILE.md). The sampled 112 MiB
`Artifact::deserialize` allocation is a **per loaded module** candidate; it is
not evidence of a 112 MiB per-instance cost. The A/B below uses the same local
WebCs and disk artifacts under a 4 GiB no-swap cgroup and CPUs 0–3.

## Source trace at pinned revisions

At Edge [`09f7f25`](https://github.com/wasmerio/edge/tree/09f7f25be0e1d3d484cf55a31c795389a385bc9c),
its package downloader disables its unbounded container memory cache and loads
WebCs from local disk. The pinned wasmer-next [`from_disk`](https://github.com/wasmerio/wasmer-next/blob/9bfdc04cc6f23c48e142ccb90386a449e6b5da11/lib/package/src/utils.rs#L40)
uses WebC `OwnedReader::from_file`, which attempts mmap for WebC v2/v3.
[`BinaryPackageCommand::atom`](https://github.com/wasmerio/wasmer-next/blob/9bfdc04cc6f23c48e142ccb90386a449e6b5da11/lib/package/src/commands.rs#L66)
cheaply clones `SharedBytes`; the resolved command layout returns an
`Arc<OwnedBuffer>`. Edge passes that owner to `Image::shared` at spawn.

For a binary Wasm command, Edge's [`prepare_for_compile`](https://github.com/wasmerio/edge/blob/09f7f25be0e1d3d484cf55a31c795389a385bc9c/crates/runtime/src/module_loader/machine.rs#L16)
gets borrowed bytes from `wat::parse_bytes`, then `.into_owned()` copies them.
[`PreparedImageCache`](https://github.com/wasmerio/edge/blob/09f7f25be0e1d3d484cf55a31c795389a385bc9c/crates/runtime/src/module_cache/prepared.rs#L13)
keys shared images by owner address/length and stores one prepared buffer;
its clones are cheap. The compiled [`EdgeModuleCache`](https://github.com/wasmerio/edge/blob/09f7f25be0e1d3d484cf55a31c795389a385bc9c/crates/runtime/src/module_cache/mod.rs#L73)
is keyed by engine identity and module hash, with a single-flight load and an
in-memory layer. The observed one-to-four PHPix ramp kept one cached module.
These source and cache checks place the command preparation and compiled
artifact copies at module load, not at every router instance.

Unpacking the exact four runtime WebCs gives command Wasm atoms of 4,753,463
bytes (SWS), 18,086,812 (Python), 56,106,344 (external Edge.js) and
37,237,109 (PHPix), 110.8 MiB in total. For these binary atoms,
`wat::parse_bytes` borrows its input but `.into_owned()` still creates one
full copy per prepared identity. This is a separate potential **per-module**
saving, capped by the prepared-image cache's 256 MB maximum and subject to
actual residency and lifetime validation; it cannot explain the 1→4 slope.

On a warm local cache hit, Edge's [`FsModuleCache::load_by_hash`](https://github.com/wasmerio/edge/blob/09f7f25be0e1d3d484cf55a31c795389a385bc9c/crates/runtime/src/module_cache/fs.rs#L106)
calls `NativeEngineExt::deserialize_from_mmapped_file_unchecked`.
That API mmaps the cache file into an `OwnedBuffer`, but pinned wasmer-runtime
[`Artifact::deserialize`](https://github.com/wasmerio/wasmer-runtime/blob/c667b569b51cbc58a51d86fd76f612aeb6328e60/lib/compiler/src/engine/artifact.rs#L330)
copies all artifact bytes into `ArtifactBuild.compilation` with `to_vec()`.
Its byte-backed code loader copies ELF load segments into anonymous mappings
and holds a second full-image `Arc<[u8]>` for lazy debug information. The
existing [`Artifact::deserialize_file`](https://github.com/wasmerio/wasmer-runtime/blob/c667b569b51cbc58a51d86fd76f612aeb6328e60/lib/compiler/src/engine/artifact.rs#L231)
sets `compilation` empty, maps ELF segments from the file, and holds an open
file for lazy debug information. Public `Module::deserialize_from_file`
already routes to it and validates native format, architecture and artifact
version. Edge writes local artifacts to a temporary file then atomically
renames them into place, and the cache path includes compiler target,
deterministic engine ID and artifact version. Neither the old nor new loader
re-hashes bytes against the key on a cache hit; both trust the local cache.

The file-backed API requires that the file's contents are not modified while
the module or an instantiated store is alive. Edge's atomic replacement and
unlink preserve existing Linux mappings and open debug-file handles. An
administrative cache deletion can make later `Module::serialize` or `size`
fail for a still-live file-backed module because those methods reopen the
path; this is a known contract of the existing Wasmer API and will be checked
against Edge's cache operations.

## Controlled A/B

The baseline Edge release is `v2026-12-13_3_09f7f25_dev1`, SHA-256
`3f80277a4b3a1ae277f9e75f889b1e1cee09f8ce67012fdcd64071c703663f92`.
The candidate changes only Edge's local file-cache call to the existing
`Module::deserialize_from_file` and adds a Linux regression test asserting a
loaded artifact maps its cache file and still serializes. The release binary
and candidate are compared in separate fresh Edge processes with the same
staged WebCs, disk compiler cache and [3,500-permit config](results/2026-12-14/tuning/admission-3500.yaml.in).
Each phase settles eight seconds and receives six fixed-deadline identity
checks at 0.5 request/s per router, as in the [corrected harness](density.py).
`memory.current`, peak, anon, file, shmem, inactive_file, process PSS and
Private_Dirty, live instances and cache entries are recorded. The HTTP client
runs outside the Edge cgroup.

The PHPix WebC is byte-identical to the original report
(`4ca285603fdeca8466b33cbf7a90eb0657ab2032c13a4853a3c37282ddfef892`).
The mixed run uses four distinct package modules: Static Web Server, Flask,
external Edge.js Fastify and PHPix. The static, Flask and derived external
WebC hashes differ from the original report because their packages were
rebuilt at a new path; within this A/B each WebC and disk artifact is the same.
Their SHA-256 values are static `a01ff373b7d023b01acf2bb02dbe852946afd73fe1dbbddd61b7bc5a51407cda`,
Flask `64c5b512754744ba91f6a14ee6c7248522ed866167d5ba9ca682cc9d6a056314`,
external Fastify `ccc84b71082346715854a90f0eaed4e2998005c2f8a26f0f52bb18c8a491cbc4`,
and PHPix `4ca285603fdeca8466b33cbf7a90eb0657ab2032c13a4853a3c37282ddfef892`.
All four use the checked-in source and route documented in the
[per-app report](EDGE-DENSITY-RESULTS.md#what-was-measured).

| Baseline phase | Checks | Settled cgroup MiB | anon / shmem MiB | Peak MiB | Module cache |
| --- | ---: | ---: | ---: | ---: | ---: |
| Idle, PHPix fresh warm-cache node | — | 103.4 | 98.2 / 0 | 103.4 | 0 memory / 1 disk |
| PHPix 1 | 6/6 | 463.7 | 442.4 / 15.1 | 463.7 | 1 memory / 1 disk |
| PHPix 4 | 24/24 | 626.6 | 558.8 / 60.4 | 626.9 | 1 memory / 1 disk |
| Idle, mixed fresh warm-cache node | — | 102.6 | 98.2 / 0 | 102.7 | 0 memory / 5 disk |
| Mixed 1 each (4 total) | 24/24 | 1,112.7 | 1,040.2 / 64.2 | 1,118.7 | 5 memory / 5 disk |
| Mixed 4 each (16 total) | 96/96 | 1,586.4 | 1,316.9 / 256.6 | 1,595.7 | 5 memory / 5 disk |

A further fresh-process repeat measured 1,342.4 MiB at one each and 1,796.5
MiB at four each, all checks healthy. Its `inactive_file` was 228.9 MiB at
four each, versus 0.35 MiB in the table's first mixed run; anon was 1,298.0
versus 1,316.9 MiB. Thus most apparent `memory.current` variation is
reclaimable file-cache charging, and the A/B must show anon, shmem, file and
inactive_file separately. Neither logical artifact size nor a single mixed
`memory.current` delta establishes resident saving under pressure.

## Measured result

The candidate Edge binary SHA-256 is `6df19dd52b359a44092074038132270007b856a71ad2efbc302da1f4f0426e14`.
It was built from the pinned commit and lockfile using Rust 1.100.0 and
`cargo build --locked --release -p edge-cli --bin edge --features jemalloc`
with two build jobs, no incremental compilation and CPUs 4–7. The release
reports its release tag; the local binary reports `edge-cli dev`. Both had
97–99 MiB idle cgroup anon. This is a source-matched A/B with different
build packaging, so the magnitude is an observed node result, not a
byte-for-byte binary diff.

In the [VMA PHPix runs](results/2026-12-14/artifact-owner/), the candidate
mapped three VMAs of the local cache ELF (13.5 MiB RSS); the release had
zero persistent cache-file VMAs. The ELF file was 98.9 MiB in both runs.
All 30 checks per run passed.

| PHPix phase | Release cgroup / anon / shmem MiB | File-backed cgroup / anon / shmem MiB |
| --- | ---: | ---: |
| Idle | 104.0 / 98.6 / 0 | 102.7 / 97.2 / 0 |
| 1 router | 487.1 / 445.1 / 15.1 | **256.1 / 195.5 / 15.1** |
| 4 routers | 649.8 / 560.9 / 60.4 | **419.6 / 312.4 / 60.4** |

The one-to-four anon slope was 115.8 MiB release and 116.9 MiB candidate
across three added routers. The ~249 MiB anon saving at one router is a
once-per-loaded-module effect; live instance cost remains. File-backed code
raises regular file charge. Cache ELF RSS is mapped pages, not its logical
size, and cgroup `file` includes `shmem`.

The [four-class mixed A/B](results/2026-12-14/artifact-owner/) used one
distinct package of each class, then four copies per class. Both binaries
passed 24/24 and 96/96 identity checks.

| Mixed phase | Release cgroup / anon / shmem MiB | File-backed cgroup / anon / shmem MiB | Release / candidate peak MiB | Release / candidate PSS MiB |
| --- | ---: | ---: | ---: | ---: |
| 1 each (4 total) | 1,112.7 / 1,040.2 / 64.2 | **632.5 / 449.5 / 64.2** | 1,118.7 / 758.4 | 1,391 / 824 |
| 4 each (16 total) | 1,586.4 / 1,316.9 / 256.6 | **1,094.9 / 716.4 / 256.6** | 1,595.7 / 1,105.0 | 1,705 / 1,123 |

At 16 mixed routers, the candidate saved 491.5 MiB total cgroup charge
and 600.5 MiB anon; file rose from 257.0 to 368.7 MiB, including the same
256.6 MiB shmem. Candidate `inactive_file` was 23.0 MiB versus release
0.35 MiB. The release repeat's 228.9 MiB `inactive_file` shows why a single
`memory.current` delta is less reliable than this paired breakdown. The
module cache stayed at five entries; its reported logical size fell from
320.8 to 72.2 MiB because `ArtifactBuild.compilation` no longer held the
native image copy.

The [matched same-app density runs](results/2026-12-14/artifact-owner/)
used the exact original PHPix WebC. At 64 routers, release Edge passed
384/384 checks at **3,864 MiB** settled and peak, anon 2,828 MiB; candidate
passed 384/384 at **3,613 MiB**, anon 2,589 MiB. The candidate also passed
**68/68 routers, 408/408 checks** at 3,858 MiB peak, then stopped at the
harness's 92% guard. Release stopped at that guard at 64. Neither run found
a failure or true maximum. Final-round end-to-end p95 was 19.6 ms release
at 64, 35.7 ms candidate at 64, and 25.9 ms candidate at 68. These short
low-rate samples do not establish a latency distribution improvement.

The file-backed path is a high-impact warm-cache fix for heterogeneous node
memory and a smaller same-app density gain. It does not address the
per-instance sealed image shmem or guest/runtime anon slope documented in
the earlier reports. Cold compilation still constructs an in-memory
artifact; the next process's disk-cache hit benefits. Binary-Wasm
preparation is a separate follow-up candidate with a 110.8 MiB logical
upper bound in this four-class mix; it needs an owner-lifetime design and
resident A/B before a source change.

## Per-class 1→4 comparison and fix PR (2026-12-15 UTC)

The [Edge fix is draft PR #3118](https://github.com/wasmerio/edge/pull/3118)
(commit `f017e25`). Its focused Linux Rust regression test passed: one test
loaded a saved artifact from the filesystem cache, found its file in
`/proc/self/maps`, and serialized the loaded module. `cargo fmt --all --
--check` and `git diff --check` passed. The test command was
`cargo test --locked --release -p edge-runtime loaded_artifact_maps_the_cache_file --quiet`
with Rust 1.100.0. No runtime engine or guest source was changed.

Fresh-process [per-class raw runs](results/2026-12-14/artifact-owner/perclass/)
used the same two binaries, four WebCs, warm disk artifacts, cgroup and CPU
limit, eight-second settle and six fixed-deadline health rounds per step.
Each baseline and candidate class passed 30/30 identity checks across 1 and
4 routers. The table shows the settled 4-router step; `file` includes `shmem`.
All memory values are MiB. Peak is cgroup `memory.peak` since process start,
so it includes startup and earlier steps.

| Class | Release cgroup / anon / file / shmem | Candidate cgroup / anon / file / shmem | Release / candidate peak | Release / candidate PSS |
| --- | ---: | ---: | ---: | ---: |
| Static Web Server | 187.3 / 162.3 / 19.1 / 4.6 | **135.6 / 125.1 / 4.7 / 4.6** | 193.2 / 140.8 | 322.6 / 273.1 |
| Flask | 434.6 / 358.2 / 69.7 / 17.3 | **254.6 / 231.2 / 17.4 / 17.3** | 445.3 / 262.3 | 585.3 / 454.2 |
| External Edge.js Fastify | 815.2 / 551.1 / 256.9 / 174.3 | **544.1 / 363.1 / 174.4 / 174.3** | 862.7 / 610.9 | 813.5 / 614.8 |
| PHPix | 649.8 / 560.9 / 60.4 / 60.4 | **419.6 / 312.4 / 60.4 / 60.4** | see VMA run / see VMA run | see VMA run / see VMA run |

The corresponding single-router settled cgroup values were static 171.8→122.1,
Flask 354.6→177.4, external Edge.js Fastify 605.7→332.5, and PHPix
487.1→256.1 MiB. Thus all four classes show a large loaded-module intercept
saving. The 1→4 slopes remain material, especially Fastify and PHPix, and
this loader change does not explain or remove them. In the external Edge.js
run, `memory.peak` at one candidate router was 447.7 MiB while settled was
332.5 MiB; peak headroom remains relevant even when settled memory improves.

The local cache path includes target, engine identity and artifact version.
The new API validates native format, architecture and artifact version, while
both old and new paths trust the local cache hit rather than re-hashing the
filename key. Edge publishes artifacts using a temporary file and atomic
rename. The file-backed API requires no in-place modification of a live cache
file. On Linux, replacing or unlinking a path preserves existing mappings and
open file handles for guest execution; however, administrative deletion of a
live path can make later `Module::serialize` or `size` fail because those
methods reopen the pathname. This limitation is stated in the fix PR and
should be considered during review.

The binary-Wasm `prepare_for_compile(...).into_owned()` copy remains a
separate source-level opportunity. Its four-command logical-size bound is
110.8 MiB; there is no measured resident saving or density gain yet, and
changing it needs owner-lifetime validation.

A [read-only PHPix VM trace](VM-COUNT-TRACE.md) subsequently observed about
seven live VMs per router and one shared compiled Artifact across 29
instantiations at four routers. Its raw GDB events and cgroup samples are
published with the trace; the per-router anon slope remains after this loader
fix.
