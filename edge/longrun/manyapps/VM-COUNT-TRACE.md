# PHPix live VM count under the file-backed Edge candidate

2026-12-15 UTC. This is a read-only diagnostic on the Edge candidate from
[draft PR #3118](https://github.com/wasmerio/edge/pull/3118), not a runtime
change. The four-router run used the same staged PHPix WebC, 4 GiB no-swap
cgroup, CPUs 0–3, warm disk artifacts, eight-second settle and six
fixed-deadline identity checks at 0.5 request/s per router as in the
[artifact A/B](ARTIFACT-OWNERSHIP.md). All 30 checks passed. The
[raw GDB event log and cgroup samples](results/2026-12-15/vmtrace/) are
included.

The local release build retained ELF symbol names. GDB attached to a fresh
Edge process before the first router and set entry breakpoints on
`Artifact::instantiate`, `VMInstance::new` and `VMInstance::drop`. The trace
logged the `Artifact::instantiate` `self` pointer in RSI, checked against
its entry disassembly (`mov %rsi,%rbp` then field accesses via RBP). It
counted creation and destruction events, without modifying runtime source.
GDB breakpoint pauses add overhead, so these runs establish object counts
and identity rather than latency. The debugger and HTTP client ran outside
the capped Edge cgroup.

| Trace | Idle anon | 1 PHPix anon | 4 PHPix anon | VM creations | VM drops during 1→4 | Loaded artifact pointers |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| First, count-only | 97.9 MiB | 197.7 MiB | 305.9 MiB | 28 | 0 | not captured correctly |
| Second, pointer-logged | 97.4 MiB | 192.1 MiB | 308.1 MiB | 29 | 0 through the four-router sample; 5 after the health phase | **one pointer for all 29 calls** |

The first seven construction events occur while warming the one-router step;
the four-router step produced 28–29 constructions in these two fresh-process
runs, about seven VMs per router. The second trace's extra construction and
later five drops show that a creation count is not a permanent object count.
At the four-router settled sample, the first trace had 28 created and no
observed drops; the second had 29 created before its delayed drops. All
29 `Artifact::instantiate` calls in the logged run used the same artifact
object (`0x772e62ad1d10` within that process), independently confirming
one compiled Artifact shared across PHPix VMs. Pointer value is process
specific. The module cache reported one in-memory PHPix entry.

The candidate's one-to-four anon increase was 108.2 MiB in the first trace
and 116.0 MiB in the second, or roughly 36–39 MiB per added router. The
file-backed loader removed the once-per-module artifact copy but did not
remove this per-router slope. Astra's source census estimated 0.2395 MiB of
cloned immutable arrays and 2.139 MiB of context-bound metadata per PHPix VM;
seven VMs would imply roughly 1.7 MiB and 15 MiB per router respectively.
Those figures are source-derived bounds, **not** measured allocation
attribution from this trace. Guest memory and other host state still need
separate attribution before a production change.

A diagnostic table-max mutation (20,759→20,760) could select Wasmer's
ordinary-table path and test the fixed-table inline allocation contribution.
It would change guest table-growth semantics; it must remain a diagnostic
fixture and cannot justify a production fix by itself. The command Wasm
atom's sole table section has `funcref`, minimum 20,759 and maximum 20,759.

A [bounded table-max diagnostic](TABLE-MAX-DIAGNOSTIC.md) subsequently
isolated about 20.5 MiB anon at four PHPix routers by changing the guest
`funcref` table maximum from 20,759 to 20,760. This altered guest semantics
and remains diagnostic evidence only.
