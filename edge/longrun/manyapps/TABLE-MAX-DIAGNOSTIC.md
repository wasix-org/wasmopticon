# PHPix fixed-table inline allocation diagnostic

2026-12-15 UTC. This is a **guest binary diagnostic, not a production
proposal**. The PHPix 0.3.1 command Wasm has one `funcref` table with
minimum and maximum 20,759. Pinned wasmer-runtime's
[`TableType::is_fixed_funcref_table`](https://github.com/wasmerio/wasmer-runtime/blob/c667b569b51cbc58a51d86fd76f612aeb6328e60/lib/types/src/types.rs#L659)
selects its inline fixed-table path when min equals max. The
[VM count trace](VM-COUNT-TRACE.md) found about seven VMs per PHPix router.
Astra's source census estimated 0.792 MiB of inline table storage per VM.

To test that owner without touching host runtime code, we patched **only** the
WebC's command Wasm table maximum to 20,760; minimum remained 20,759. The
[exact-file patcher](results/2026-12-15/vmtrace/mutate-phpix-table-max.py)
checks the original WebC SHA-256
`d2d30af332fe34d8190a086174a3961906b5f752e1e740f9092f35ffa0ac9050`
and changes one byte at WebC offset 37,758. The mutated WebC SHA-256 is
`ac74b895e258dc52c6a5f2c05fb8e5d7b42d3982e43b79c0dea3ae1bc77bdba5`.
The original and mutated package retain their package name/version; each was
staged separately in a diagnostic local state with the unchanged PHP starter
WebC. The new Wasm hash generated a separate compiler artifact. Each package
was first run once to warm its disk artifact, then measured in a fresh Edge
process. Both warm runs and both measurement runs are in the
[raw JSONL](results/2026-12-15/tablemax/).

Both measured runs used Edge candidate SHA-256
`6df19dd52b359a44092074038132270007b856a71ad2efbc302da1f4f0426e14`,
the 3,500-permit config, one 4 GiB no-swap cgroup, CPUs 0–3, eight-second
settles and six fixed-deadline identity checks at 0.5 request/s per router.
The client was outside the cgroup. Both runs passed 30/30 checks. All values
below are MiB, from the settled sample; peak is process-lifetime cgroup
`memory.peak`.

| PHPix routers | Original max 20,759: cgroup / anon / shmem / peak | Diagnostic max 20,760: cgroup / anon / shmem / peak |
| --- | ---: | ---: |
| 0 | 101.9 / 97.2 / 0 / 101.9 | 102.2 / 97.2 / 0 / 102.2 |
| 1 | 215.8 / 195.6 / 15.1 / 216.7 | 215.9 / 194.8 / 15.1 / 215.9 |
| 4 | 379.1 / 311.5 / 60.4 / 379.6 | **358.5 / 291.0 / 60.4 / 358.5** |

At four routers the diagnostic saved **20.5 MiB anon** and 20.6 MiB total
cgroup charge, while shmem stayed 60.4 MiB. The one-to-four anon slope fell
from 115.9 to 96.2 MiB over three added routers, or 6.6 MiB per router.
Seven VMs times Astra's 0.792 MiB inline-table estimate is 5.5 MiB/router,
consistent in scale but not an allocation-level proof. The smaps profiler grouped the four guest linear-memory tails at 70.8 MiB
original and 71.2 MiB mutated, a 0.4 MiB difference; most of the 20.5 MiB
anon delta sits outside those identified guest tails. The two processes had
80 threads at four routers. Last-round p95 was 3.4 ms original and 3.8 ms
mutated over four requests; this short low-rate probe does not establish a
performance result.

Changing the maximum changes `table.grow` semantics, so the patched guest
cannot be deployed as a memory optimization. A host policy to route large
fixed tables through ordinary table storage could preserve guest semantics,
but that would be a **new runtime mechanism** requiring design agreement,
correctness tests and a larger performance study. Even if its observed
per-router saving held, roughly 30+ MiB anon per PHPix router remains in
this 1→4 probe; it does not resolve the main density gap alone.

A [matched open-loop load follow-up](PHP-BLOCKING-LOAD.md) found that the
max+1 table can raise CPU and p99 for one router at 600 requests/s, while
four routers with a controlled blocking-thread cap showed no penalty in two
short repeats. Uncapped high-rate results were dominated by PHPix guest
thread-pool growth and HTTP 503s, so this table mutation is still not a
production recommendation.
