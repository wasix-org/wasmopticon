#!/usr/bin/env python3
"""Node memory across apps (AI-written): fresh node, then for each app a low-rate
Artillery plateau, wait for zero instances (60 s TTL), sample cgroup anon. A ratchet
shows as anon at zero instances rising app after app. Output: OUT/ratchet.jsonl."""
import argparse
import json
import time
from pathlib import Path

import lrlib as L

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--apps", nargs="+", default=["sws", "fastify", "laravel", "fastapi-sql"])
parser.add_argument("--rate", type=float, default=5)
parser.add_argument("--seconds", type=int, default=60)
parser.add_argument("--out", type=Path, default=L.EVIDENCE / "ratchet")
parser.add_argument("--no-lock", action="store_true")
args = parser.parse_args()
args.out.mkdir(parents=True, exist_ok=True)
L.check_disk()
lock = None if args.no_lock else L.host_lock("longrun ratchet")
if lock:
    lock.__enter__()
try:
    L.node_sh("restart")
    rows = [{"phase": "fresh", **L.sample()}]
    for app in args.apps:
        L.upsert(app)
        L.wait_ready(app)
        s = L.artillery(app, L.HTTP_PORT, args.out / f"{app}.json", rate=args.rate, duration=args.seconds,
                        host=L.domain(app), cpus="4-5")
        busy = L.sample()
        deadline = time.time() + 180
        while time.time() < deadline and L.instances():
            time.sleep(2)
        time.sleep(5)
        rows.append({"phase": "after", "app": app, "error_rate": s.get("error_rate"), "busy": busy, **L.sample()})
        L.log(app, "err", s.get("error_rate"), "anon busy", busy.get("anon_mb"), "anon at zero", rows[-1].get("anon_mb"),
              "instances", rows[-1].get("instances"))
    with (args.out / "ratchet.jsonl").open("a") as handle:
        for row in rows:
            handle.write(json.dumps(row) + "\n")
finally:
    if lock:
        lock.__exit__(None, None, None)
