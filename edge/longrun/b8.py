#!/usr/bin/env python3
"""B8 / edge#3078 check (AI-written): instance churn every 180 s under steady traffic.

For each given Edge binary: restart the long-run node on it, upsert lr-fastify,
send 1 request/s with Host lr-fastify.edge.localhost for --seconds (default
420 s = 7 min), and count "starting reusable instance" log lines and distinct
x-edge-instance-id values. Before the fix, expect 3 (one new instance per 180 s
domain re-resolve); with the fix, 1. Output: OUT/b8.jsonl.
"""

import argparse
import hashlib
import json
import re
import time
from pathlib import Path

import lrlib as L


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binaries", nargs="+")
    parser.add_argument("--seconds", type=int, default=420)
    parser.add_argument("--out", type=Path, default=L.EVIDENCE / "b8")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    with L.host_lock("longrun b8 repro"):
        for binary in args.binaries:
            with open(binary, "rb") as handle:
                sha = hashlib.file_digest(handle, "sha256").hexdigest()
            L.node_sh("restart", extra_env={"EDGE_BIN": binary})
            log = L.node_log()
            L.upsert("fastify")
            started = time.time()
            ids, statuses = [], {}
            while time.time() - started < args.seconds:
                t = time.time()
                r = L.request("fastify", "/", timeout=30)
                statuses[r["status"]] = statuses.get(r["status"], 0) + 1
                if r.get("instance") and (not ids or ids[-1][1] != r["instance"]):
                    ids.append((round(t - started, 1), r["instance"]))
                time.sleep(max(0.0, 1 - (time.time() - t)))
            text = re.sub(r"\x1b\[[0-9;]*m", "", log.read_text(errors="replace"))
            spawns = [line[11:19] for line in text.splitlines()
                      if "starting reusable instance" in line and "javascript-fastify-edgejs" in line]
            row = {"binary": binary, "sha256": sha, "seconds": args.seconds, "statuses": statuses,
                   "spawns": len(spawns), "spawn_times": spawns, "instance_changes": ids,
                   "distinct_instances": len({i for _, i in ids}), "log": str(log)}
            with (args.out / "b8.jsonl").open("a") as handle:
                handle.write(json.dumps(row) + "\n")
            L.log(f"{Path(binary).name} sha {sha[:8]}: spawns={len(spawns)} at {spawns} "
                  f"distinct_instances={row['distinct_instances']} statuses={statuses}")
        L.node_sh("restart")  # back to the baseline binary


if __name__ == "__main__":
    main()
