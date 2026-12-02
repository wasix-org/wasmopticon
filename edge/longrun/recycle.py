#!/usr/bin/env python3
"""Stage 4 lifetime recycling (AI-written).

Restarts the long-run node with longrun/prodlife/platform.yaml.in
(instance_max_lifetime_graceful 50s, _hard 120s), then sends sustained
closed-loop traffic for --seconds: sws every 0.1 s, fastify every 0.2 s,
and three back-to-back SSE loops (each stream lasts 2 s and must carry both
events). Polls instance-list every 2 s. Pass: no failed request, every SSE
stream complete, and every app recycled at least twice (distinct instance
ids). Restores the default config afterwards. Output: OUT/recycle.jsonl
(summary) and OUT/recycle-requests.jsonl.
"""

import argparse
import json
import threading
import time
from pathlib import Path

import lrlib as L


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=int, default=330)
    parser.add_argument("--out", type=Path, default=L.EVIDENCE / "recycle")
    parser.add_argument("--no-lock", action="store_true")
    parser.add_argument("--keep-config", action="store_true", help="do not restore the default config")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    L.check_disk()
    lock = None if args.no_lock else L.host_lock("longrun recycle")
    if lock:
        lock.__enter__()
    try:
        L.node_sh("restart", variant="prodlife")
        apps = ["sws", "fastify", "sse"]
        for app in apps:
            L.upsert(app)
            L.wait_ready(app)
        offset = L.node_log().stat().st_size
        loops = [L.Traffic("sws", interval=0.1, timeout=20), L.Traffic("fastify", interval=0.2, timeout=20)]
        loops += [L.Traffic("sse", path="/events", interval=0, timeout=30, check=L.sse_check) for _ in range(3)]
        listing = []
        stop = threading.Event()

        def poll():
            while not stop.is_set():
                try:
                    rows = L.instances()
                    listing.append({"t": time.time(), "instances": [
                        {"id": r["instance_id"][:8], "state": r.get("lifecycle_state"), "draining": r.get("draining"),
                         "active": r.get("active_requests"), "created": r["created_at"]["seconds"]} for r in rows]})
                except Exception as error:  # noqa: BLE001
                    listing.append({"t": time.time(), "error": str(error)[:200]})
                stop.wait(2)

        poller = threading.Thread(target=poll, daemon=True)
        poller.start()
        for loop in loops:
            loop.start()
        deadline = time.time() + args.seconds
        while time.time() < deadline:
            time.sleep(5)
            L.check_disk()
        results = {f"{loop.app}#{i}": loop.stop() for i, loop in enumerate(loops)}
        stop.set()
        poller.join()
        with (args.out / "recycle-requests.jsonl").open("w") as handle:
            for key, rows in results.items():
                for r in rows:
                    handle.write(json.dumps({"loop": key, **r}) + "\n")
        with (args.out / "recycle-instances.jsonl").open("w") as handle:
            for row in listing:
                handle.write(json.dumps(row) + "\n")
        summary = {"seconds": args.seconds, "config": "graceful 50s / hard 120s", "loops": {},
                   "node_log_hits": L.log_scan(L.node_log(), offset)[:20], "node": L.sample()}
        by_app = {}
        for key, rows in results.items():
            failed = [r for r in rows if r["status"] != 200 or r.get("content_ok") is False]
            by_app.setdefault(key.split("#")[0], set()).update(r.get("instance") for r in rows if r.get("instance"))
            summary["loops"][key] = {"n": len(rows), "failed": len(failed),
                                     "failed_samples": [{k: r.get(k) for k in ("t", "status", "error", "outcome", "content_ok", "total", "instance")}
                                                        for r in failed][:10],
                                     "max_total": max((r["total"] for r in rows), default=None)}
        summary["instances_per_app"] = {app: len(ids) for app, ids in by_app.items()}
        summary["pass"] = all(v["failed"] == 0 for v in summary["loops"].values()) and \
            all(n >= 2 for n in summary["instances_per_app"].values())
        with (args.out / "recycle.jsonl").open("a") as handle:
            handle.write(json.dumps(summary) + "\n")
        L.log(json.dumps(summary))
    finally:
        if not args.keep_config:
            L.node_sh("restart")
        if lock:
            lock.__exit__(None, None, None)


if __name__ == "__main__":
    main()
