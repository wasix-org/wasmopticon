#!/usr/bin/env python3
"""perf profile of the Edge node across C1 and C2 requests (AI-written helper for coldstart.py).

usage: coldstart_profile.py <case> <outdir> [c2_reps]
Records perf.c1.data (first request after restart) and perf.c2.data (c2_reps
scale-to-zero wake-ups) with call graphs, plus the request rows."""
import importlib.machinery, json, os, subprocess, sys, time
from pathlib import Path
HERE = Path(__file__).resolve().parent
cs = importlib.machinery.SourceFileLoader("cs", str(HERE / "coldstart.py")).load_module()
case, outdir = sys.argv[1], Path(sys.argv[2]); reps = int(sys.argv[3]) if len(sys.argv) > 3 else 10
outdir.mkdir(parents=True, exist_ok=True)
class A: pass
a = A(); a.edge_bin = str(cs.N / "dev/edge-local/target/release/edge"); a.state = str(cs.N / "edge-state-cs")
a.port_base = 10000; a.edge_cpus = "0-3"; a.idle_ttl = 2; a.memory_max = os.environ.get("EDGE_MEMORY_MAX", "3G")
mapping = json.loads((Path(a.state) / "cs-routers.json").read_text()); index = json.loads((Path(a.state) / "index.json").read_text())
pkg = index["webc"][mapping[case]["sha256"]]
node = cs.Node(a); node.start(Path(a.state) / "data-c1")
def perf(name):
    p = subprocess.Popen(["sudo", "-n", "perf", "record", "-F", "1999", "-g", "--call-graph", "dwarf,16384", "-p", str(node.pid),
                          "-o", str(outdir / f"perf.{name}.data")], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(1.0); return p
def stop(p):
    subprocess.run(["sudo", "-n", "kill", "-INT", str(p.pid)]); p.wait()
out = str(outdir / "rows.jsonl")
try:
    p = perf("c1"); cs.edge_request(node, case, mapping[case], pkg, "C1", 0, out); stop(p)
    node.wait_idle(pkg.split("@")[0])
    p = perf("c2")
    for i in range(reps):
        node.wait_idle(pkg.split("@")[0]); cs.edge_request(node, case, mapping[case], pkg, "C2", i, out)
    stop(p)
finally:
    node.stop()
subprocess.run(["sudo", "-n", "chown", "-R", f"{os.getuid()}:{os.getgid()}", str(outdir)])
