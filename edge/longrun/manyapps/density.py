#!/usr/bin/env python3
"""Bounded Edge density probe for four already staged fixture packages.

Run against a node started by edge/node.sh. Configuration is via EDGE_BIN,
EDGE_STATE, EDGE_PORT_BASE, EDGE_CAP_BYTES, DENSITY_OUT and DENSITY_STEPS.
"""

import concurrent.futures
import json
import os
import pathlib
import subprocess
import sys
import time
import urllib.request
import yaml
import copy

ROOT = pathlib.Path(__file__).resolve().parents[3]
STATE = pathlib.Path(os.environ.get("EDGE_STATE", ROOT / ".bench-state")).resolve()
EDGE = os.environ.get("EDGE_BIN", "edge")
BASE = int(os.environ.get("EDGE_PORT_BASE", "12000"))
CAP = int(os.environ.get("EDGE_CAP_BYTES", str(4 * 1024**3)))
CG = pathlib.Path(
    os.environ.get(
        "EDGE_CGROUP", f"/sys/fs/cgroup/system.slice/wasmopticon-edge-{BASE}.service"
    )
)
ENV = {
    **os.environ,
    "EDGE_NODEAPI_ENDPOINT": f"http://127.0.0.1:{BASE + 51}",
    "EDGE_NODEAPI_TOKEN": "local-insecure",
    "EDGE_NODEAPI_SERVER": "127.0.0.1",
}
INDEX = json.loads((STATE / "index.json").read_text())["cases"]
SOURCES = {
    "static": INDEX["static/static-web-server"]["package_id"],
    "python": INDEX["python/flask-starter-suite"]["package_id"],
    "node": INDEX["javascript/fastify-edgejs"]["external_package_id"],
    "php": INDEX["php/php-starter-suite"]["package_id"],
}
TEMPLATES = {
    "static": "static-static-web-server",
    "python": "python-flask-starter-suite",
    "node": "javascript-fastify-edgejs",
    "php": "php-php-starter-suite",
}
OUT = pathlib.Path(os.environ.get("DENSITY_OUT", ROOT / ".density")).resolve()
OUT.mkdir(exist_ok=True)


def api(*args):
    p = subprocess.run(
        [EDGE, "api", *args], env=ENV, capture_output=True, text=True, timeout=30
    )
    if p.returncode:
        raise RuntimeError(p.stderr[-500:])
    return p.stdout


def request(name):
    req = urllib.request.Request(
        f"http://127.0.0.1:{BASE + 80}/", headers={"Host": name + ".edge.localhost"}
    )
    t = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            data = r.read()
            return {
                "name": name,
                "status": r.status,
                "bytes": len(data),
                "seconds": round(time.monotonic() - t, 3),
                "instance": r.headers.get("x-edge-instance-id"),
                "ok": r.status == 200 and bool(data),
            }
    except Exception as e:
        return {
            "name": name,
            "error": str(e)[:160],
            "seconds": round(time.monotonic() - t, 3),
            "ok": False,
        }


def sample(label):
    pid = int((STATE / "node.pid").read_text())
    mem = {
        k: int(v)
        for k, v in (
            line.split()[:2] for line in (CG / "memory.stat").read_text().splitlines()
        )
    }
    ev = {
        k: int(v)
        for k, v in (
            line.split()[:2] for line in (CG / "memory.events").read_text().splitlines()
        )
    }
    cpu = {
        k: int(v)
        for k, v in (
            line.split()[:2] for line in (CG / "cpu.stat").read_text().splitlines()
        )
    }
    ps = {
        k: int(v.split()[0])
        for k, v in (
            line.split(":", 1)
            for line in pathlib.Path(f"/proc/{pid}/smaps_rollup")
            .read_text()
            .splitlines()
            if ":" in line
        )
        if k
        in (
            "Rss",
            "Pss",
            "Pss_Anon",
            "Pss_File",
            "Pss_Shmem",
            "Private_Clean",
            "Private_Dirty",
            "Shared_Clean",
            "Shared_Dirty",
        )
    }
    status = {
        k: v.strip()
        for k, v in (
            line.split(":", 1)
            for line in pathlib.Path(f"/proc/{pid}/status").read_text().splitlines()
            if ":" in line
        )
        if k in ("VmSize", "VmRSS", "RssAnon", "RssFile", "RssShmem", "Threads")
    }
    rows = json.loads(api("workload", "instance-list", "--json") or "[]")
    if isinstance(rows, dict):
        rows = rows.get("instances") or rows.get("items") or []
    cache = api("module", "stats", "--local")
    result = {
        "t": time.time(),
        "label": label,
        "memory_current": int((CG / "memory.current").read_text()),
        "anon": mem.get("anon"),
        "file": mem.get("file"),
        "shmem": mem.get("shmem"),
        "file_mapped": mem.get("file_mapped"),
        "active_file": mem.get("active_file"),
        "inactive_file": mem.get("inactive_file"),
        "slab": mem.get("slab"),
        "oom": ev.get("oom"),
        "oom_kill": ev.get("oom_kill"),
        "cpu_usec": cpu.get("usage_usec"),
        "smaps_rollup_kb": ps,
        "process": status,
        "instances": len(rows),
        "module_cache_stats": cache,
    }
    if os.environ.get("DENSITY_PROFILE") == "1":
        result["profile"] = json.loads(
            subprocess.check_output(
                [sys.executable, str(pathlib.Path(__file__).with_name("profile.py")), label],
                env=ENV,
                text=True,
                timeout=30,
            )
        )
    return result


def upsert(name, source):
    cat = name.split("-")[1]
    entity = copy.deepcopy(
        yaml.safe_load((STATE / "routers" / (TEMPLATES[cat] + ".yaml")).read_text())
    )
    entity["meta"]["name"] = name
    entity["spec"]["domains"] = [name + ".edge.localhost"]
    entity["spec"]["routes"][0]["handler"]["spawn"]["source"] = source
    path = OUT / (name + ".json")
    path.write_text(json.dumps(entity))
    api("confdb", "entity-upsert", str(path))


def run(classes, tag):
    log = OUT / (tag + ".jsonl")
    names = []
    steps = [
        int(x) for x in os.environ.get("DENSITY_STEPS", "1,2,4,8,16,32").split(",")
    ]
    with log.open("w") as f:

        def write(row):
            f.write(json.dumps(row) + "\n")
            f.flush()

        write(
            {
                "event": "config",
                "tag": tag,
                "classes": classes,
                "sources": SOURCES,
                "cap_bytes": CAP,
                "steps": steps,
                "settle_s": 8,
                "health_rate_per_app": 0.5,
                "health_s": 12,
            }
        )
        write({"event": "sample", **sample("baseline")})
        for target in steps:
            new = []
            for cat in classes:
                for i in range(
                    len([n for n in names if n.startswith("density-" + cat + "-")]),
                    target,
                ):
                    name = f"density-{cat}-{i:03d}"
                    upsert(name, SOURCES[cat])
                    new.append(name)
            with concurrent.futures.ThreadPoolExecutor(
                max_workers=min(16, len(new) or 1)
            ) as pool:
                responses = list(pool.map(request, new))
            names.extend(new)
            write({"event": "warm", "target_per_class": target, "responses": responses})
            time.sleep(8)
            end = time.monotonic() + 12
            health_rows = []
            while time.monotonic() < end:
                with concurrent.futures.ThreadPoolExecutor(
                    max_workers=min(32, len(names))
                ) as pool:
                    checks = list(pool.map(request, names))
                lat = sorted(r["seconds"] for r in checks if r["ok"])
                health = {
                    "event": "health",
                    "target_per_class": target,
                    "ok": sum(r["ok"] for r in checks),
                    "total": len(checks),
                    "p95_s": lat[min(len(lat) - 1, int(0.95 * len(lat)))]
                    if lat
                    else None,
                    "bad": [r for r in checks if not r["ok"]][:5],
                }
                health_rows.append(health)
                write(health)
                time.sleep(min(2, max(0, end - time.monotonic())))
            s = sample(f"{target}_per_class")
            write({"event": "sample", **s})
            if (
                s["memory_current"] > 0.92 * CAP
                or s["oom_kill"]
                or not all(r["ok"] for r in responses)
                or any(r["ok"] != r["total"] for r in health_rows)
            ):
                write(
                    {
                        "event": "stop",
                        "reason": "memory_or_oom_or_health",
                        "target_per_class": target,
                    }
                )
                break
    print(log)


if __name__ == "__main__":
    if len(sys.argv) < 3 or any(c not in SOURCES for c in sys.argv[2:]):
        sys.exit("usage: density.py TAG [static|python|node|php]...")
    if (
        int((CG / "memory.max").read_text()) != CAP
        or int((CG / "memory.swap.max").read_text()) != 0
    ):
        sys.exit(f"expected cgroup {CG} with memory.max={CAP}, memory.swap.max=0")
    tag = sys.argv[1]
    classes = sys.argv[2:]
    run(classes, tag)
