#!/usr/bin/env python3
"""Stage 4 node restart under traffic, and compiler_cache integrity (AI-written).

term: closed-loop traffic to sws and fastapi-sql (direct Host); after 20 s
      `node.sh restart` (SIGTERM, graceful); traffic continues 40 s.
kill: the same, but SIGKILL the node pid, then `node.sh start`.
compile-kill: stop the node, move compiler_cache aside, start, send the first
      request to an app (compile starts), SIGKILL after --kill-delay s, start
      again and require every app to serve and the node log to show no cache
      load errors. Repeats for each delay. The moved-aside cache is deleted
      after a passing run (it is a copy of what the node rebuilds).
Recorded per phase: errors before/after the restart window, the outage
window, the first successful request after restart (C1), whether lr-*
routers persisted (confdb export), node log hits. Output: OUT/restart.jsonl.
"""

import argparse
import json
import os
import shutil
import signal
import time
from pathlib import Path

import lrlib as L

APPS = ["sws", "fastapi-sql"]


def routers_present():
    out = L.edge_api("confdb", "export")
    return sorted({a for a in L.APPS if f'"lr-{a}"' in out.stdout})


def window(results, t0, t1):
    before = [r for r in results if r["t"] < t0]
    during = [r for r in results if t0 <= r["t"] < t1]
    after = [r for r in results if r["t"] >= t1]
    first_ok = next((r for r in after if r["status"] == 200), None)
    last_ok_before = max((r["t"] for r in results if r["t"] < t1 and r["status"] == 200), default=None)
    first_ok_after = next((r["t"] for r in results if r["t"] > (last_ok_before or 0) and r["status"] == 200), None)
    bad = lambda rows: [r for r in rows if r["status"] != 200]  # noqa: E731
    return {"n_before": len(before), "bad_before": len(bad(before)), "n_during": len(during),
            "bad_during": len(bad(during)), "n_after": len(after), "bad_after": len(bad(after)),
            "bad_after_samples": [(r["status"], r.get("error"), r.get("outcome")) for r in bad(after)][:5],
            "during_kinds": sorted({str(r["status"]) + ":" + (r.get("error") or "").split(":")[0] for r in during}),
            "outage_s": round(first_ok_after - last_ok_before, 2) if first_ok_after and last_ok_before else None,
            "first_ok_after": {k: first_ok.get(k) for k in ("ttfb", "instance", "outcome")} if first_ok else None}


def restart_phase(kind, out):
    for app in APPS:
        L.upsert(app)
        L.wait_ready(app)
    offset_log = L.node_log()
    offset = offset_log.stat().st_size
    loops = [L.Traffic(app, interval=0.2, timeout=20) for app in APPS]
    for loop in loops:
        loop.start()
    time.sleep(20)
    old_pid = L.node_pid()
    t0 = time.time()
    if kind == "term":
        rc = L.node_sh("restart")
    else:
        os.kill(old_pid, signal.SIGKILL)
        for _ in range(100):
            if L.node_pid() is None:
                break
            time.sleep(0.1)
        rc = L.node_sh("start")
    t1 = time.time()
    time.sleep(40)
    results = [loop.stop() for loop in loops]
    row = {"phase": kind, "rc": rc, "old_pid": old_pid, "new_pid": L.node_pid(), "restart_s": round(t1 - t0, 2),
           "routers_persisted": routers_present(), "apps": {app: window(res, t0, t1) for app, res in zip(APPS, results)},
           "old_log_hits": L.log_scan(offset_log, offset, ("panicked", " ERROR ", "corrupt"))[:10],
           "new_log_hits": L.log_scan(L.node_log(), 0, ("panicked", " ERROR ", "corrupt", "compiler_cache", "invalid"))[:10]}
    row["pass"] = rc == 0 and all(a["bad_after"] == 0 and a["bad_before"] == 0 for a in row["apps"].values()) and \
        set(APPS) <= set(row["routers_persisted"])
    with (out / "restart.jsonl").open("a") as handle:
        handle.write(json.dumps(row) + "\n")
    L.log(json.dumps(row))


def compile_kill(out, delays, app):
    cache = L.STATE / "data/compiler_cache"
    for delay in delays:
        L.node_sh("stop")
        aside = cache.with_name(f"compiler_cache.aside-{int(time.time())}")
        if cache.exists():
            cache.rename(aside)
        L.node_sh("start")
        for a in L.APPS:
            if a != "django":
                L.upsert(a)
        log1 = L.node_log()
        holder = {}
        import threading
        th = threading.Thread(target=lambda: holder.update(L.request(app, L.APPS[app]["ready"], timeout=60)))
        th.start()
        time.sleep(delay)
        pid = L.node_pid()
        lines = "".join(open(log1, errors="replace").readlines())
        compile_started = "starting compilation" in lines
        compile_done_before_kill = lines.count("module compilation succeeded")
        os.kill(pid, signal.SIGKILL)
        th.join(70)
        cache_files_after_kill = sum(len(f) for _, _, f in os.walk(cache)) if cache.exists() else 0
        L.node_sh("start")
        results = {}
        for a in ("sws", "fastify", "laravel", "fastapi-sql", "sse", "largebody"):
            r = L.request(a, L.APPS[a]["ready"], timeout=180)
            r.pop("body", None)
            results[a] = (r["status"], r.get("ttfb"), r.get("outcome"))
        # Second start from the now-populated cache, to load what was just written.
        L.node_sh("restart")
        reload = {}
        for a in results:
            r = L.request(a, L.APPS[a]["ready"], timeout=180)
            reload[a] = (r["status"], r.get("ttfb"), r.get("outcome"))
        hits = L.log_scan(L.node_log(), 0, ("panicked", " ERROR ", "corrupt", "invalid", "deserializ", "failed to load"))
        row = {"phase": "compile-kill", "app": app, "delay_s": delay, "compile_started_before_kill": compile_started,
               "compiles_done_before_kill": compile_done_before_kill, "killed_request": {k: holder.get(k) for k in ("status", "error")},
               "cache_files_after_kill": cache_files_after_kill, "after_restart": results, "after_reload": reload,
               "log_hits": hits[:10]}
        row["pass"] = all(v[0] == 200 for v in results.values()) and all(v[0] == 200 for v in reload.values())
        with (out / "restart.jsonl").open("a") as handle:
            handle.write(json.dumps(row) + "\n")
        L.log(json.dumps(row))
        if row["pass"] and aside.exists():
            shutil.rmtree(aside)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phases", nargs="+", choices=("term", "kill", "compile-kill"))
    parser.add_argument("--kill-delays", type=float, nargs="+", default=[0.5, 1.5, 3.0])
    parser.add_argument("--kill-app", default="fastapi-sql")
    parser.add_argument("--out", type=Path, default=L.EVIDENCE / "restart")
    parser.add_argument("--no-lock", action="store_true")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    L.check_disk()
    lock = None if args.no_lock else L.host_lock("longrun restart")
    if lock:
        lock.__enter__()
    try:
        for phase in args.phases:
            if phase == "compile-kill":
                compile_kill(args.out, args.kill_delays, args.kill_app)
            else:
                restart_phase(phase, args.out)
    finally:
        if lock:
            lock.__exit__(None, None, None)


if __name__ == "__main__":
    main()
