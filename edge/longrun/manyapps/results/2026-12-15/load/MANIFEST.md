# Raw load-run groups

Each run directory has `summary.jsonl`, per-request `requests-*.csv.gz`, and
half-second `memory-*.csv.gz`. CSV timestamps are monotonic milliseconds in
the Node client; summary timestamps and cgroup samples identify the server
process. Decompress with `gzip -dc`.

| Group | Router count | PHPix dependency | `PHPIX_BLOCKING_THREADS_MAX` | `PHPIX_LOG` | Node agent sockets | Use |
| --- | ---: | --- | --- | --- | ---: | --- |
| `table-single` | 1 | original or max+1 by directory name | unset | unset | 512 | valid one-router 200/600-rate cost; max in-flight 20 |
| `table-cap4` | 4 | original or max+1 by directory name | 4 | unset | 4,096 | controlled table comparison |
| `corrected/table-*` | 4 | original or max+1 by directory name | unset | unset | 4,096 | table overload observation |
| `corrected/blocking-*` | 4 | original | unset or 4 by directory name | unset | 4,096 | primary blocking-cap comparison |
| `blocking-debug` | 4 | original | unset or 4 by directory name | `phpix::php::thread_pool=debug` | 512 | thread retirement and PHP worker evidence; logging perturbs latency |
| `blocking-clean-exploratory` | 4 | original | unset or 4 by directory name | unset | 512 | earlier exploratory run; agent queue possible at high rate |

The original PHPix dependency WebC SHA-256 is
`d2d30af332fe34d8190a086174a3961906b5f752e1e740f9092f35ffa0ac9050`;
max+1 is `ac74b895e258dc52c6a5f2c05fb8e5d7b42d3982e43b79c0dea3ae1bc77bdba5`.
`summary.jsonl` records the exact WebC and Edge binary SHA-256, offered rate,
correctness, cgroup CPU and memory. All runs used
`PHPIX_PHP_THREADS=1`, Edge CPUs 0–3, a 4 GiB no-swap cgroup and the
3,500-permit node template. The HTTP client was outside that cgroup on CPUs
4–7. The PHP starter source and package WebC were unchanged across variants.
The debug-log run includes compressed Edge logs for source-level PHP worker
evidence; it is excluded from clean latency comparisons.
