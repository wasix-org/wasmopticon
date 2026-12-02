#!/usr/bin/env python3
"""Stage 4 soak (AI-written).

Runs Artillery against several apps at once (direct Host, each at a fixed
rate, about 30 % of its load knee) for --minutes, while sampling the node
every 60 s: RSS/HWM, cgroup anon/file, fds, threads, instance count,
compiler_cache size, free disk. Stops itself below 10 GB free. Artillery
runs in 5-minute segments so the error rate and latency trend are visible
over time and a stop loses at most one segment. Output: OUT/samples.jsonl,
OUT/<app>-seg<k>.json, OUT/segments.jsonl, OUT/summary.json.
The whole soak is one exclusive host-lock hold, so keep --minutes <= 40.
"""

import argparse
import json
import threading
import time
from pathlib import Path

import lrlib as L


def knee_rates(fallback={"sws": 10, "fastify": 10, "laravel": 3, "fastapi-sql": 3}):
    """30 % of the highest error-free direct-mode rate per app (the knee)."""
    rates = dict(fallback)
    path = L.EVIDENCE / "load/summary.jsonl"
    if path.exists():
        best = {}
        for line in path.open():
            row = json.loads(line)
            if row["mode"] == "direct" and row.get("error_rate") == 0:
                best[row["app"]] = max(best.get(row["app"], 0), row["rate"])
        for app, knee in best.items():
            if app in rates:
                rates[app] = max(1, round(0.3 * knee, 1))
    rates["sse"] = 1  # closed loop of SSE streams, not Artillery
    return rates


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--minutes", type=int, default=40)
    parser.add_argument("--segment", type=int, default=300)
    parser.add_argument("--rates", type=json.loads, default=None,
                        help='JSON {app: rate}; default 30 %% of each app\'s direct-mode knee from the load sweep')
    parser.add_argument("--out", type=Path, default=L.EVIDENCE / "soak")
    parser.add_argument("--no-lock", action="store_true")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    if args.rates is None:
        args.rates = knee_rates()
    L.log("soak rates", args.rates)
    L.check_disk()
    lock = None if args.no_lock else L.host_lock("longrun soak")
    if lock:
        lock.__enter__()
    sampler = None
    try:
        for app in args.rates:
            L.upsert(app)
            L.wait_ready(app)
        offset = L.node_log().stat().st_size
        sampler = L.Sampler(args.out / "samples.jsonl", interval=60)
        sampler.start()
        # sse has no Artillery scenario: a closed loop of 2 s streams instead.
        sse = L.Traffic("sse", path="/events", interval=1.0, timeout=30, check=L.sse_check) if "sse" in args.rates else None
        if sse:
            sse.start()
        end = time.time() + args.minutes * 60
        seg = 0
        while time.time() < end - 30 and not sampler.disk_low:
            duration = int(min(args.segment, end - time.time()))
            results = {}
            threads = []
            for app, rate in args.rates.items():
                if app == "sse" or not rate:
                    continue
                target = args.out / f"{app}-seg{seg}.json"
                th = threading.Thread(target=lambda a=app, r=rate, t=target: results.__setitem__(
                    a, L.artillery(a, L.HTTP_PORT, t, rate=r, duration=duration, host=L.domain(a), cpus="4-7")))
                th.start()
                threads.append(th)
            for th in threads:
                th.join()
            row = {"segment": seg, "t": time.time(), "duration": duration, "results": results, "node": L.sample()}
            if sse:
                recent = [r for r in sse.results if r["t"] > time.time() - duration]
                row["sse"] = {"n": len(recent), "failed": sum(1 for r in recent if r["status"] != 200 or not r.get("content_ok"))}
            with (args.out / "segments.jsonl").open("a") as handle:
                handle.write(json.dumps(row) + "\n")
            L.log(f"segment {seg}", {a: (r.get("requests"), r.get("error_rate"), r.get("p95")) for a, r in results.items()},
                  row.get("sse"), {k: row["node"].get(k) for k in ("vmrss_mb", "anon_mb", "fds", "threads", "instances")})
            seg += 1
        sse_rows = sse.stop() if sse else []
        sampler.stop()
        disk_low, sampler = sampler.disk_low, None
        summary = {"minutes": args.minutes, "rates": args.rates, "segments": seg, "disk_low": disk_low,
                   "node_log_hits": L.log_scan(L.node_log(), offset)[:30],
                   "sse": {"n": len(sse_rows), "failed": sum(1 for r in sse_rows if r["status"] != 200 or not r.get("content_ok"))}}
        (args.out / "summary.json").write_text(json.dumps(summary, indent=2))
        L.log(json.dumps(summary))
        if disk_low or seg * args.segment < (args.minutes - 1) * 60:
            raise SystemExit(f"soak incomplete: {seg} segments, disk_low={disk_low}")
    finally:
        if sampler:
            sampler.stop()
        if lock:
            lock.__exit__(None, None, None)


if __name__ == "__main__":
    main()
