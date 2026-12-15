#!/usr/bin/env python3
"""B17 (AI agent, Claude): sample `edge api workload instance-list` every 2 s into inst.jsonl (count, draining, ids)."""
import json, os, subprocess, sys, time
edge, base, out = os.environ["EDGE_BIN"], int(os.environ["EDGE_PORT_BASE"]), sys.argv[1]
env = {**os.environ, "EDGE_NODEAPI_ENDPOINT": f"http://127.0.0.1:{base + 51}", "EDGE_NODEAPI_TOKEN": "local-insecure",
       "EDGE_NODEAPI_SERVER": "127.0.0.1"}
with open(out, "a") as fh:
    while True:
        t = time.time()
        try:
            r = subprocess.run([edge, "api", "workload", "instance-list", "--json"], env=env, capture_output=True, text=True, timeout=20)
            rows = json.loads(r.stdout or "[]") if r.returncode == 0 else None
        except Exception:  # noqa: BLE001
            rows = None
        if rows is None:
            fh.write(json.dumps({"t": round(t, 2), "error": True}) + "\n")
        else:
            fh.write(json.dumps({"t": round(t, 2), "n": len(rows), "draining": sum(1 for x in rows if x.get("draining")),
                                 "ids": [[x["instance_id"], (x.get("created_at") or {}).get("seconds"), bool(x.get("draining")),
                                          x.get("app_id") or x.get("instance_hash")] for x in rows]}) + "\n")
        fh.flush()
        time.sleep(max(0.0, 2 - (time.time() - t)))
