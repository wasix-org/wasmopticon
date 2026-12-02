#!/usr/bin/env python3
"""Stage 4 load sweep: Edge via hostproxy, Edge with a direct Host, and the v2 CLI.

Written by an AI agent (Claude). For each app, runs the app's perf/*.yml
Artillery scenario at increasing arrival rates (one plateau per rate) until
the first plateau with errors (the knee), in three modes:
  proxy  - hostproxy.py on a loopback port -> Edge (as the suite lane does)
  direct - Artillery straight at Edge with Host: lr-<app>.edge.localhost
  v2     - `wasmer-v2 run --publish` of the same WebC and env, same rates
Each app is one batch under the exclusive host lock. Results land in
OUT/<app>/<mode>-r<rate>.json (+ .log); existing results are skipped, so a
rerun resumes. OUT/summary.jsonl gets one row per plateau.

Edge must run pinned (EDGE_CPUS=0-3); v2 is pinned to the same CPUs and
Artillery to 4-5.
"""

import argparse
import json
import time
from pathlib import Path

import lrlib as L

RATES = {"sws": [5, 10, 20, 40, 80, 160], "fastify": [5, 10, 20, 40, 80, 160], "laravel": [2, 5, 10, 20, 40, 80], "fastapi-sql": [2, 5, 10, 20, 40, 80]}


def run_mode(app, mode, rates, out, duration, stop_at_error=True):
    appdir = out / app
    appdir.mkdir(parents=True, exist_ok=True)
    proc = None
    rows = []
    try:
        if mode == "v2":
            port, proc = L.start_v2(app, appdir, cpus="0-3")
            host = None
        elif not L.node_pid():
            # The node died (OOM) in an earlier mode: restart it, keep sweeping the other modes.
            L.node_sh("restart")
            L.upsert(app)
        if mode == "v2":
            pass
        elif mode == "proxy":
            L.wait_ready(app)
            port, proc = L.start_hostproxy(app, appdir)
            host = None
        else:
            L.wait_ready(app)
            port, host = L.HTTP_PORT, L.domain(app)
        warm = appdir / f"{mode}-warmup.json"
        L.artillery(app, port, warm, rate=rates[0], duration=15, host=host, cpus="4-5")
        for rate in rates:
            L.check_disk()
            target = appdir / f"{mode}-r{rate}.json"
            if target.exists():
                summary = L.summarize(target)
            else:
                log_offset = L.node_log().stat().st_size
                before = L.sample()
                summary = L.artillery(app, port, target, rate=rate, duration=duration, host=host, cpus="4-5")
                summary["node_log_hits"] = L.log_scan(L.node_log(), log_offset)[:10]
                summary["node_before"], summary["node_after"] = before, L.sample()
                if mode == "v2":
                    summary["v2_alive"] = proc.proc.poll() is None
            row = {"app": app, "mode": mode, "rate": rate, "duration": duration, **summary}
            rows.append(row)
            with (out / "summary.jsonl").open("a") as handle:
                handle.write(json.dumps(row) + "\n")
            L.log(app, mode, f"rate={rate}", f"req={summary.get('requests')}", f"err={summary.get('error_rate')}",
                  f"p95={summary.get('p95')}", f"codes={summary.get('codes')}", f"errors={summary.get('errors')}")
            if stop_at_error and (summary.get("error_rate") or 0) > 0:
                break
    finally:
        if proc:
            proc.stop()
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apps", nargs="+", default=list(RATES))
    parser.add_argument("--modes", nargs="+", default=["direct", "proxy", "v2"])
    parser.add_argument("--duration", type=int, default=30)
    parser.add_argument("--rates", type=float, nargs="+", help="override the per-app ladder")
    parser.add_argument("--out", type=Path, default=L.EVIDENCE / "load")
    parser.add_argument("--no-lock", action="store_true", help="dry runs only")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    for app in args.apps:
        rates = args.rates or RATES[app]
        done = args.out / app / "done"
        if done.exists():
            L.log(app, "already done")
            continue
        L.check_disk()
        lock = L.host_lock(f"longrun load {app}") if not args.no_lock else None
        if lock:
            lock.__enter__()
        try:
            # Fresh node per app: node memory ratchets up per app served (see longrun.md), and an
            # accumulated heap from earlier apps would OOM the capped node mid-sweep.
            L.node_sh("restart")
            L.upsert(app)
            knee_rates = rates
            for mode in args.modes:
                rows = run_mode(app, mode, rates if mode != "v2" else knee_rates, args.out, args.duration)
                if mode == "direct" and rows:
                    # v2 runs the same rates Edge reached, plus one beyond its knee.
                    reached = [r["rate"] for r in rows]
                    knee_rates = rates[: min(len(rates), len(reached) + 1)]
                L.purge(app)
            done.write_text(time.ctime())
        finally:
            if lock:
                lock.__exit__(None, None, None)


if __name__ == "__main__":
    main()
