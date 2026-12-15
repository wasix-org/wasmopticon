# PHPix blocking-pool and table-load follow-up (2026-12-15 UTC)

This follows the [idle table diagnostic](TABLE-MAX-DIAGNOSTIC.md) and
[VM count trace](VM-COUNT-TRACE.md). The largest PHPix memory growth under
request pressure came from guest-named threads, not additional Edge routers or
sealed images. A four-CPU fixture setting, `PHPIX_BLOCKING_THREADS_MAX=4`,
removed that growth in the tested starter workload. This report does **not**
change PHPix's upstream default or propose changing guest table semantics.

## Reproduction and protocol

The Edge candidate is the file-backed-loader build from
[draft PR #3118](https://github.com/wasmerio/edge/pull/3118), SHA-256
`6df19dd52b359a44092074038132270007b856a71ad2efbc302da1f4f0426e14`.
The original PHPix dependency WebC is
`d2d30af332fe34d8190a086174a3961906b5f752e1e740f9092f35ffa0ac9050`
(`phpix/phpix-84-32bit@0.3.1`); the diagnostic table-max+1 WebC is
`ac74b895e258dc52c6a5f2c05fb8e5d7b42d3982e43b79c0dea3ae1bc77bdba5`.
Both use the same [starter source](../../../php/php-starter-suite/app/index.php),
starter WebC, `PHPIX_PHP_THREADS=1`, and HTTP router. The request is
`GET /?bench=N` with the router's Host header. A response passes only if it
is HTTP 200 and contains `PHP code tester Sandbox Online`, `PHP Version =>
8.4.` and `Random number` in the expected page format. The query parameter
prevents an intermediary from treating repeated URLs as one cached response.

Each run starts a fresh Edge process with warm disk artifacts, a 4 GiB
no-swap cgroup and CPU affinity 0–3. The client runs outside the cgroup on
CPUs 4–7. After initial router warm-up and an eight-second settle, the
[load harness](tablemax_load.py) sends 200 requests/s/router for ten seconds
to warm PHPix's worker pools, then uses absolute open-loop deadlines for
15-second measured phases at 200 and/or 600 requests/s/router, as recorded
in each run's config row. It records every
request and samples cgroup CPU, anon, file, shmem, memory.current/peak,
thread count, live Edge instances and client scheduling delay. Runs are
repeated in fresh processes with reversed variant order. The
[Node 26.13.1 client](tablemax_client.js), SHA-256
`d931c649850ffa7155b8ceffb400dc916ef325866e509cc52ae36e33e8fbb9a9`,
uses keep-alive and a 4,096-socket limit; its measured agent-queue peak was
**zero in every corrected run**. P95/p99 below include client scheduling and
network time; raw requests include separate start and deadline stamps. The
[raw run summaries, per-request CSV.gz and memory samples](results/2026-12-15/load/)
are published. The earlier exploratory client had a 512-socket limit, which
could queue requests in slow four-router runs; those runs are labeled
`blocking-clean-exploratory` or `table-single` in raw data and do not support
four-router high-rate latency claims.

## Table path: memory gain versus request cost

With one router and 600 requests/s, the original fixed table passed 9,000/9,000
requests in both fresh runs at 0.488 and 0.498 Edge CPU cores, p99 2.26 and
2.27 ms. The max+1 diagnostic also passed 9,000/9,000, but used 0.704 and
0.684 cores, p99 3.45 and 3.04 ms. Concurrent requests peaked at only 6–20,
far below the exploratory client's 512-socket limit. At 200 requests/s, CPU
ranges overlapped (0.226–0.255 original; 0.230–0.253 mutated cores). This
one-router workload shows a cost at 600 requests/s, though it does not
identify the exact instruction responsible.

To compare four routers without uncontrolled guest thread growth, both table
variants were then run with `PHPIX_BLOCKING_THREADS_MAX=4`. All four 600-rate
runs passed 36,000/36,000 checks, kept 92–93 threads and had zero client
agent queue. Values are individual fresh runs, not averages:

| Table, cap=4 | Edge CPU cores at 600/router | P99 end-to-end ms | Settled anon MiB | Threads |
| --- | ---: | ---: | ---: | ---: |
| Original, repeat 1 | 1.800 | 3.3 | 357.3 | 93 |
| Original, repeat 2 | 1.738 | 3.0 | 356.6 | 93 |
| Max+1, repeat 1 | 1.428 | 2.7 | **326.4** | 92 |
| Max+1, repeat 2 | 1.649 | 2.9 | **322.6** | 93 |

At 200/router, all four capped runs passed 12,000/12,000; p99 ranged
2.3–4.7 ms and CPU 0.560–0.820 cores. The four-router 600-rate results
show no penalty from the mutated table in this particular capped setup,
while the one-router results did. The table mutation changes `table.grow`
semantics, so it remains diagnostic only. A host policy to select ordinary
table storage for large fixed tables needs design agreement and broader
correctness/performance tests before a production change.

Without a blocking-thread cap, the corrected four-router 600-rate table
runs were unstable: original responses were 35,067/36,000 and
35,709/36,000; mutated responses were 34,865/36,000 and 36,000/36,000.
Failures were HTTP 503. Thread counts ranged 274–419 and p99 ranged
36–796 ms across the variants. Those runs measure overload and cannot
isolate indirect-call cost. The Edge cgroup stayed below 1.5 GiB peak and
reported no OOM or OOM kill.

## Blocking-thread cap: same guest WebC, same request rate

The corrected comparison below used **the unmodified PHPix WebC** in all
runs. Only the router environment differed: the original leaves
`PHPIX_BLOCKING_THREADS_MAX` unset; the tuned router sets it to `4`.
`PHPIX_PHP_THREADS=1` remained set in both. Each run offered 36,000 requests
to four routers over 15 seconds (600/s/router). All four runs had four Edge
instances, four distinct response instance IDs, 60.4 MiB shmem, no OOM,
and zero client agent queue.

| Config, repeat | Correct / offered | Edge CPU cores | P99 ms | Settled anon MiB | Peak cgroup MiB | Threads |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Unset, 1 | 35,898 / 36,000 | 3.151 | 278.3 | 983.4 | 1,129.3 | 311 |
| Unset, 2 | 35,703 / 36,000 | 2.207 | 538.0 | 1,142.9 | 1,297.1 | 365 |
| **Cap 4, 1** | **36,000 / 36,000** | 2.233 | **4.1** | **354.4** | **480.2** | **94** |
| **Cap 4, 2** | **36,000 / 36,000** | 2.000 | **3.4** | **354.5** | **480.6** | **94** |

The 102 and 297 incorrect responses in the unset runs were HTTP 503, not
wrong PHP content. The capped runs completed every offered request at the
planned 2,400/s aggregate rate. CPU comparisons are affected by the unset
runs' failed work, but the result is still a concrete improvement in
correctness, tail latency, resident anon and peak memory for this workload.
The capped setting is included as an **opt-in four-CPU benchmark config** in
[`phpix-4cpu.env`](results/2026-12-14/tuning/phpix-4cpu.env) and applied by
[`density.py`](density.py) when `DENSITY_PHP_BLOCKING_THREADS_MAX=4` is set.
Omitting that variable reproduces the original baseline. The setting is
specific to this four-CPU, mostly nonblocking PHP page; a workload with
blocking I/O or a larger CPU budget may need another cap.

## Thread identity and retirement

A separate debug-log trial used `PHPIX_LOG=phpix::php::thread_pool=debug` in
both routers. The PHPix log reported `max_threads=1` and spawned PHP worker
`0` for each router. Under 600 requests/s/router, the unset blocking pool
reached 281 guest-named `i-*` threads and 1,020 MiB anon; cap=4 reached
45 `i-*` threads and 365 MiB anon. At every checkpoint both had four Edge
instances and four `memfd:wasixv2-image` FDs; shmem stayed 60.4 MiB. About
12 seconds after traffic stopped, both had 29 `i-*` threads, consistent with
temporary guest blocking-pool growth. At 40 seconds, anon was still 974 MiB
unset and 423 MiB capped; it had declined since the 12-second sample but
had not returned to the pre-burst level. These data identify thread growth
and later retirement, **not** a proven leak or unreclaimable memory. The
debug-log trial itself had 32 HTTP 503s unset and none capped; debug logging
adds work and is excluded from the clean performance table above.

The previously measured 28–29 `VMInstance::new` calls at four *idle* PHPix
routers establish about seven VMs per router before load. This load probe
counts live Edge instances, image memfds and guest-named host threads, but
it does not directly count VM objects during the burst. The `i-*` threads
are consistent with guest runtime blocking workers; the cap A/B strongly
identifies that pool as the controllable source of the burst's thread and
anon growth. A VM-object trace under this request pressure would need
separate low-overhead instrumentation.
