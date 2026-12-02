#!/usr/bin/env python3
"""Run every Stage 4 step in order, each under its own exclusive host-lock hold (AI-written).

Resumable: a step whose OUT/steps/<name>.done exists is skipped; load and
s2z also resume inside the step. Start detached: edge/longrun/run.sh all all.py
"""

import subprocess
import sys
import time

import lrlib as L

STEPS = [
    ("ratchet", ["ratchet.py"]),  # jemalloc re-check of the glibc ratchet (B1a)
    ("load", ["load.py"]),
    # B3 re-check on the jemalloc build: fastify Edge vs v2 at 80 and 160/s.
    ("fastify-jemalloc", ["load.py", "--apps", "fastify", "--modes", "direct", "proxy", "v2", "--rates", "80", "160",
                          "--out", str(L.EVIDENCE / "load-jemalloc")]),
    ("conc", ["conc.py", "conc"]),
    ("purge", ["conc.py", "purge"]),
    ("restart", ["restart.py", "term", "kill", "compile-kill"]),
    ("recycle", ["recycle.py"]),
    ("s2z", ["s2z.py"]),
    ("soak", ["soak.py", "--minutes", "40"]),
]


def main():
    only = sys.argv[1:]
    steps = L.EVIDENCE / "steps"
    steps.mkdir(parents=True, exist_ok=True)
    for name, argv in STEPS:
        if only and name not in only:
            continue
        marker = steps / f"{name}.done"
        if marker.exists():
            L.log(f"step {name}: already done")
            continue
        if not L.edge_bin_ok():
            L.log(f"stopping: {L.EDGE_BIN} is not the baseline sha {L.EDGE_SHA[:8]}")
            return 1
        if L.free_gb() < L.MIN_FREE_GB:
            L.log("stopping: disk below 10 GB")
            return 1
        if name not in ("load", "ratchet", "fastify-jemalloc"):  # load restarts per app itself
            # Fresh node per step (memory ratchets per app served); multi-app steps get 6G.
            L.node_sh("restart", memory_max={"s2z": "6G", "soak": "5G"}.get(name, "4G"))
        L.log(f"step {name}: start")
        rc = subprocess.run([sys.executable, *argv]).returncode
        L.log(f"step {name}: rc={rc}")
        if rc == 0:
            marker.write_text(time.ctime() + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
