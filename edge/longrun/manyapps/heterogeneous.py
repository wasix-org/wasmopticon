#!/usr/bin/env python3
"""One distinct WebC per router, followed by selected same-WebC replicas.

Use the staged WebCs and a node started by edge/node.sh. The cap and request
protocol are the same as density.py; results are JSONL in HETERO_OUT.
"""

import concurrent.futures
import copy
import hashlib
import json
import os
import pathlib
import threading
import time
import urllib.request

import yaml

import density

ROOT = pathlib.Path(__file__).resolve().parents[3]
STATE = density.STATE
INDEX = density.INDEX
OUT = pathlib.Path(os.environ.get("HETERO_OUT", ROOT / ".bench-results/hetero"))
OUT.mkdir(parents=True, exist_ok=True)
LOG = OUT / "heterogeneous.jsonl"
CAP = 4 * 1024**3

# Different checked-in WebCs. The JavaScript routers use the external Edge.js
# package, like the per-app density run; PHPix profile variants are one WebC.
CASES = [
    ("static/static-web-server", "static"),
    ("static/static-website", "static"),
    ("python/flask-starter-suite", "python"),
    ("python/python-http-server-suite", "python"),
    ("python/fastapi-http-suite", "python"),
    ("php/php-starter-suite", "php"),
    ("php/phpix-starter:workers-1", "php"),
    ("php/phpix-io-suite:upload", "php"),
    ("javascript/fastify-edgejs", "node"),
    ("javascript/node-http-edgejs", "node"),
    ("javascript/hono-edgejs", "node"),
]
REPLICAS = [
    "static/static-web-server",
    "python/flask-starter-suite",
    "php/php-starter-suite",
    "javascript/fastify-edgejs",
]


def write(handle, row):
    handle.write(json.dumps({"t": time.time(), **row}) + "\n")
    handle.flush()


def source(label):
    row = INDEX[label]
    return row["external_package_id"] if label.startswith("javascript/") else row["package_id"]


def template(label):
    return STATE / "routers" / (INDEX[label]["slug"] + ".yaml")


def name(label, replica):
    return "hetero-" + INDEX[label]["slug"] + f"-{replica}"


def upsert(label, replica):
    router = copy.deepcopy(yaml.safe_load(template(label).read_text()))
    router["meta"]["name"] = name(label, replica)
    router["spec"]["domains"] = [name(label, replica) + ".edge.localhost"]
    router["spec"]["routes"][0]["handler"]["spawn"]["source"] = source(label)
    path = OUT / (name(label, replica) + ".json")
    path.write_text(json.dumps(router))
    density.api("confdb", "entity-upsert", str(path))


def check(name):
    req = urllib.request.Request(
        f"http://127.0.0.1:{density.BASE + 80}/",
        headers={"Host": name + ".edge.localhost"},
    )
    start = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=60) as response:
            body = response.read()
            return {
                "name": name,
                "status": response.status,
                "bytes": len(body),
                "body_sha256": hashlib.sha256(body).hexdigest(),
                "body_preview": body[:100].decode("utf-8", "replace"),
                "seconds": round(time.monotonic() - start, 3),
                "ok": response.status == 200 and bool(body),
            }
    except Exception as error:
        return {"name": name, "error": str(error)[:160], "seconds": round(time.monotonic() - start, 3), "ok": False}


def round_trip(names):
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(32, len(names))) as pool:
        return list(pool.map(check, names))


def new_images(seen):
    pid = int((STATE / "node.pid").read_text())
    found = []
    for path in pathlib.Path(f"/proc/{pid}/fd").iterdir():
        try:
            if "memfd:wasixv2-image" not in os.readlink(path):
                continue
            stat = path.stat()
            key = (stat.st_dev, stat.st_ino)
            if key in seen:
                continue
            seen.add(key)
            digest = hashlib.sha256()
            with path.open("rb") as handle:
                while chunk := handle.read(1024 * 1024):
                    digest.update(chunk)
            found.append({"inode": stat.st_ino, "allocated_bytes": stat.st_blocks * 512,
                          "logical_bytes": stat.st_size, "sha256": digest.hexdigest()})
        except (FileNotFoundError, PermissionError):
            pass
    return found


def measured_phase(handle, label, names, labels, expected_hashes):
    time.sleep(8)
    rows = []
    for round_row in density.open_loop_checks(names, check):
        checks = round_row["checks"]
        for response in checks:
            case = labels[response["name"]]
            identity = ("PHP code tester Sandbox Online" in response.get("body_preview", "")
                        if case in ("php/php-starter-suite", "php/phpix-starter:workers-1")
                        else response.get("body_sha256") == expected_hashes.get(response["name"]))
            response["ok"] = response["ok"] and identity
        rows.extend(checks)
        good = sorted(r["end_to_end_s"] for r in checks if r["ok"])
        write(handle, {"event": "health", "phase": label, "ok": sum(r["ok"] for r in checks),
                       "round": round_row["round"], "submitted_s": round_row["submitted_s"],
                       "max_client_queue_s": max(r["client_queue_s"] for r in checks),
                       "total": len(checks), "p95_s": good[min(len(good) - 1, int(0.95 * len(good)))] if good else None,
                       "bad": [r for r in checks if not r["ok"]][:5]})
    write(handle, {"event": "sample", "phase": label, **density.sample(label)})
    return all(r["ok"] for r in rows)


def main():
    if int((density.CG / "memory.max").read_text()) != CAP or int((density.CG / "memory.swap.max").read_text()) != 0:
        raise SystemExit("expected 4 GiB no-swap cgroup")
    names = []
    labels = {}
    expected_hashes = {}
    seen = set()
    heartbeat_stop = threading.Event()
    heartbeat_rows = []

    def heartbeat():
        while not heartbeat_stop.is_set():
            if names:
                heartbeat_rows.append({"t": time.time(), "checks": round_trip(names.copy())})
            heartbeat_stop.wait(2)

    with LOG.open("w") as log:
        write(log, {"event": "config", "cases": CASES, "replicas": REPLICAS,
                    "sources": {label: source(label) for label, _ in CASES},
                    "cap_bytes": CAP, "swap_max_bytes": 0, "cpus": "0-3",
                    "settle_s": 8, "health_rate_per_app": 0.5, "health_rounds": 6})
        write(log, {"event": "sample", "phase": "baseline", **density.sample("baseline")})
        thread = threading.Thread(target=heartbeat, daemon=True)
        thread.start()
        try:
            for label, cls in CASES:
                router = name(label, 0)
                upsert(label, 0)
                warm = check(router)
                if not warm["ok"]:
                    warm = check(router)
                if warm["ok"]:
                    names.append(router)
                    labels[router] = label
                    expected_hashes[router] = warm.get("body_sha256")
                images = new_images(seen)
                write(log, {"event": "warm", "class": cls, "case": label, "router": router,
                            "response": warm, "new_images": images})
                if not warm["ok"]:
                    write(log, {"event": "stop", "reason": "warm_failed", "case": label})
                    break
                time.sleep(1)
        finally:
            heartbeat_stop.set()
            thread.join(timeout=65)
        write(log, {"event": "heartbeat", "rounds": len(heartbeat_rows),
                    "ok": sum(r["ok"] for row in heartbeat_rows for r in row["checks"]),
                    "total": sum(len(row["checks"]) for row in heartbeat_rows),
                    "bad": [r for row in heartbeat_rows for r in row["checks"] if not r["ok"]][:5]})
        if len(names) != len(CASES):
            return
        if not measured_phase(log, "unique", names, labels, expected_hashes):
            write(log, {"event": "stop", "reason": "unique_health"})
            return
        for replicas in (2, 4):
            for label in REPLICAS:
                for replica in range(1 if replicas == 2 else 2, replicas):
                    router = name(label, replica)
                    upsert(label, replica)
                    warm = check(router)
                    if warm["ok"]:
                        names.append(router)
                        labels[router] = label
                        expected_hashes[router] = warm.get("body_sha256")
                    write(log, {"event": "warm", "class": label.split('/')[0], "case": label,
                                "router": router, "response": warm, "new_images": new_images(seen)})
                    if not warm["ok"]:
                        write(log, {"event": "stop", "reason": "replica_warm_failed", "router": router})
                        return
            if not measured_phase(log, f"replicas_{replicas}", names, labels, expected_hashes):
                write(log, {"event": "stop", "reason": "replica_health", "replicas": replicas})
                return
            if int((density.CG / "memory.current").read_text()) > 0.92 * CAP:
                write(log, {"event": "stop", "reason": "memory_guard", "replicas": replicas})
                return
    print(LOG)


if __name__ == "__main__":
    main()
