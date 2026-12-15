#!/usr/bin/env python3
"""Stage 4 concurrency / scale-up and purge-mid-stream (AI-written).

conc:  50 concurrent slow requests against Edge (direct Host):
       - sse: GET /events (2 s server-sent stream, two events)
       - largebody: POST /round-trip with an 8 MiB body, echoed back
       while instance-list is polled every 0.5 s. Pass: no 5xx/transport
       errors (queueing is fine), every SSE stream has both events, every
       echo matches. Records max instances.
purge: start a streaming request (SSE, or a 16 MiB echo), send
       x-edge-purge-instances mid-stream, and record whether the client got
       a clean completion or a clean error within the timeout (never a hang).
Each mode runs under the exclusive host lock. Output: OUT/<mode>.jsonl.
"""

import argparse
import hashlib
import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import lrlib as L

BODY = os.urandom(8 * 2**20)
BIG = os.urandom(16 * 2**20)


def sse_once(timeout=60):
    r = L.request("sse", "/events", timeout=timeout)
    body = r.pop("body", b"")
    r["events_ok"] = body.count(b"event: progress") == 2 and b"data: end" in body
    return r


def echo_once(payload=BODY, timeout=120):
    r = L.request("largebody", "/round-trip", method="POST", body=payload, timeout=timeout,
                  headers={"Content-Type": "application/octet-stream"})
    body = r.pop("body", b"")
    r["echo_ok"] = hashlib.sha256(body).digest() == hashlib.sha256(payload).digest()
    return r


class InstancePoller(threading.Thread):
    def __init__(self, app):
        super().__init__(daemon=True)
        self.app, self.counts, self.stop_event = app, [], threading.Event()

    def run(self):
        while not self.stop_event.is_set():
            try:
                self.counts.append(len(L.instances(self.app)))
            except Exception:  # noqa: BLE001
                self.counts.append(-1)
            self.stop_event.wait(0.5)


def conc(out, n, rounds):
    rows = []
    for app, fn in (("sse", sse_once), ("largebody", echo_once)):
        L.upsert(app)
        L.wait_ready(app)
        for rnd in range(rounds):
            if rnd == 1:
                # Second round starts from zero instances (scale-up from cold).
                L.purge(app)
                time.sleep(3)
            poller = InstancePoller(app)
            poller.start()
            started = time.time()
            with ThreadPoolExecutor(n) as pool:
                results = list(pool.map(lambda _: fn(), range(n)))
            poller.stop_event.set()
            poller.join()
            statuses = {}
            for r in results:
                statuses[r["status"]] = statuses.get(r["status"], 0) + 1
            ok_key = "events_ok" if app == "sse" else "echo_ok"
            totals = sorted(r["total"] for r in results)
            row = {"app": app, "round": rnd, "cold": rnd == 1, "n": n, "wall_s": round(time.time() - started, 2),
                   "statuses": statuses, "content_ok": sum(1 for r in results if r.get(ok_key)),
                   "errors": [r.get("error") for r in results if r.get("error")][:5],
                   "distinct_instances": len({r.get("instance") for r in results if r.get("instance")}),
                   "max_instances_listed": max(poller.counts or [0]), "total_p50": totals[n // 2],
                   "total_max": totals[-1], "pass": statuses.get(200, 0) == n and sum(1 for r in results if r.get(ok_key)) == n}
            rows.append(row)
            L.log(json.dumps(row))
    with (out / "conc.jsonl").open("a") as handle:
        for row in rows:
            handle.write(json.dumps(row) + "\n")


def purge_mid(out, repeats):
    rows = []
    for app in ("sse", "largebody"):
        L.upsert(app)
        for i in range(repeats):
            L.wait_ready(app)
            holder = {}
            stream = threading.Thread(target=lambda: holder.update(sse_once(timeout=90) if app == "sse"
                                                                   else echo_once(BIG, timeout=90)))
            started = time.time()
            stream.start()
            time.sleep(0.5 if app == "sse" else 0.2)
            p = L.purge(app)
            p.pop("body", None)
            stream.join(120)
            hung = stream.is_alive()
            r = holder
            row = {"app": app, "i": i, "hung": hung, "elapsed": round(time.time() - started, 2), "status": r.get("status"),
                   "error": r.get("error"), "content_ok": r.get("events_ok", r.get("echo_ok")),
                   "purge_status": p.get("status"), "purge_outcome": p.get("outcome")}
            # Clean = complete and correct, or an explicit error status/transport error; a 200 with a
            # truncated/incorrect body is a silent corruption.
            row["clean"] = not hung and (row["content_ok"] or row["status"] != 200)
            rows.append(row)
            L.log(json.dumps(row))
            time.sleep(1)
    with (out / "purge.jsonl").open("a") as handle:
        for row in rows:
            handle.write(json.dumps(row) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("conc", "purge"))
    parser.add_argument("--n", type=int, default=50)
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--repeats", type=int, default=10)
    parser.add_argument("--out", type=Path, default=L.EVIDENCE / "conc")
    parser.add_argument("--no-lock", action="store_true")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    L.check_disk()
    offset = L.node_log().stat().st_size
    lock = None if args.no_lock else L.host_lock(f"longrun {args.mode}")
    if lock:
        lock.__enter__()
    try:
        conc(args.out, args.n, args.rounds) if args.mode == "conc" else purge_mid(args.out, args.repeats)
    finally:
        if lock:
            lock.__exit__(None, None, None)
    hits = L.log_scan(L.node_log(), offset)
    (args.out / f"{args.mode}-node-log-hits.txt").write_text("\n".join(hits) + "\n")
    L.log("node log hits:", len(hits))


if __name__ == "__main__":
    main()
