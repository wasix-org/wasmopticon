#!/usr/bin/env python3
"""Stage 4 scale-to-zero (AI-written).

Each round: wait (polling instance-list every 2 s) until none of the apps
has an instance, which takes reuse_last_instance_ttl_secs (60 s) after the
last request; then send one request to each app in turn and record status,
TTFB (the C2 instance-cold latency) and the new instance id. fastapi-sql
runs on a shared Edge volume: each round writes a todo and checks that every
todo from earlier rounds is still there (volume state survives zero).
Pass: instance-list empty before every request, every request 200, volume
state intact. Resumable: rounds already in OUT/s2z.jsonl are skipped.
Batches of `--batch` rounds run under one exclusive host-lock hold.
"""

import argparse
import json
import time
from pathlib import Path

import lrlib as L


def wait_zero(apps, timeout):
    started = time.time()
    while time.time() - started < timeout:
        live = {app: len(L.instances(app)) for app in apps}
        if not any(live.values()):
            return round(time.time() - started, 1), live
        time.sleep(2)
    return None, live


def todo_titles():
    r = L.request("fastapi-sql", "/api/todos", timeout=60)
    try:
        return r["status"], {t["title"] for t in json.loads(r["body"])}
    except (ValueError, KeyError, TypeError):
        return r["status"], set()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apps", nargs="+", default=["sws", "fastify", "laravel", "fastapi-sql", "sse"])
    parser.add_argument("--rounds", type=int, default=20)
    parser.add_argument("--batch", type=int, default=10, help="rounds per lock hold (~90 s each)")
    parser.add_argument("--out", type=Path, default=L.EVIDENCE / "s2z")
    parser.add_argument("--no-lock", action="store_true")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    results = args.out / "s2z.jsonl"
    done = {json.loads(line)["round"] for line in results.open()} if results.exists() else set()
    for app in args.apps:
        L.upsert(app)
    pending = [r for r in range(args.rounds) if r not in done]
    while pending:
        batch, pending = pending[: args.batch], pending[args.batch:]
        L.check_disk()
        lock = None if args.no_lock else L.host_lock("longrun s2z")
        if lock:
            lock.__enter__()
        try:
            for rnd in batch:
                offset = L.node_log().stat().st_size
                waited, live = wait_zero(args.apps, 240)
                row = {"round": rnd, "t": time.time(), "zero_wait_s": waited, "zero": waited is not None, "live": live,
                       "requests": {}, "node_at_zero": L.sample(), "cgroup_at_zero": L.cgroup_mem()}
                for app in args.apps:
                    r = L.request(app, L.APPS[app]["ready"], timeout=120)
                    r.pop("body", None)
                    row["requests"][app] = r
                if "fastapi-sql" in args.apps:
                    _, before = todo_titles()
                    expected = {f"s2z-{i}" for i in done}
                    write = L.request("fastapi-sql", "/api/todos", method="POST",
                                      body=json.dumps({"title": f"s2z-{rnd}"}),
                                      headers={"Content-Type": "application/json"})
                    row["volume"] = {"missing": sorted(expected - before), "write_status": write["status"]}
                    done.add(rnd)
                row["node_log_hits"] = L.log_scan(L.node_log(), offset)[:5]
                row["pass"] = row["zero"] and all(r["status"] == 200 for r in row["requests"].values()) and \
                    not row.get("volume", {}).get("missing") and row.get("volume", {}).get("write_status", 201) == 201
                with results.open("a") as handle:
                    handle.write(json.dumps(row) + "\n")
                L.log(f"round {rnd} zero_wait={waited} pass={row['pass']}",
                      {a: (r["status"], r.get("ttfb")) for a, r in row["requests"].items()}, row.get("volume"))
        finally:
            if lock:
                lock.__exit__(None, None, None)


if __name__ == "__main__":
    main()
