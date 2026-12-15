#!/usr/bin/env python3
"""Node memory across instance recycles (AI-written).

Starts from a fresh node start (warm compiler_cache), then for --cycles
cycles: purge the app's instance with x-edge-purge-instances (the purge
request is served by a new instance), send --requests requests, sample the
node. Optionally waits for zero instances at the end (idle TTL) and samples
again. A per-instance leak shows as anon memory growing linearly with the
cycle count while the live instance count stays at 1.
Output: OUT/<app>.jsonl.
"""

import argparse
import json
import time
from pathlib import Path

import lrlib as L


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app", default="sse")
    parser.add_argument("--cycles", type=int, default=20)
    parser.add_argument("--requests", type=int, default=5)
    parser.add_argument("--restart", action="store_true", help="restart the node first")
    parser.add_argument("--idle", type=int, default=90, help="seconds to wait for zero instances at the end")
    parser.add_argument("--out", type=Path, default=L.EVIDENCE / "leak")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    out = (args.out / f"{args.app}.jsonl").open("a")

    def record(phase, **extra):
        row = {"phase": phase, "app": args.app, **extra, **L.sample()}
        out.write(json.dumps(row) + "\n")
        out.flush()
        L.log(phase, extra, {k: row.get(k) for k in ("anon_mb", "vmrss_mb", "instances", "threads", "fds", "oom_kill")})

    if args.restart:
        L.node_sh("restart")
    L.upsert(args.app)
    time.sleep(2)
    record("fresh")
    L.wait_ready(args.app)
    record("first-instance")
    path = "/events" if args.app == "sse" else L.APPS[args.app]["ready"]
    for cycle in range(args.cycles):
        p = L.purge(args.app)
        statuses = [p["status"]] + [L.request(args.app, path, timeout=60)["status"] for _ in range(args.requests)]
        time.sleep(1)
        record("cycle", cycle=cycle, statuses=statuses)
        if L.node_pid() is None:
            record("node-died", cycle=cycle)
            return
    if args.idle:
        deadline = time.time() + args.idle
        while time.time() < deadline and L.instances(args.app):
            time.sleep(2)
        time.sleep(5)
        record("idle-zero")


if __name__ == "__main__":
    main()
