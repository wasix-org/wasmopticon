#!/usr/bin/env python3
"""Stage 1: send GET / to every staged "deployed as written" router.

Routers come from stage.py ($EDGE_STATE/routers, loaded at node start). Each
case gets one request with a long timeout, then a second warm one. Records
status, x-edge-request-outcome, time to first byte, compile log lines and
compiler_cache growth, as JSON lines in --output.
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import time
from fnmatch import fnmatchcase
from pathlib import Path

ANSI = re.compile(r"\x1b\[[0-9;]*m")


def du_mb(path):
    total = 0
    for root, _, files in os.walk(path):
        for name in files:
            try:
                total += os.lstat(os.path.join(root, name)).st_size
            except OSError:
                pass
    return round(total / 1e6, 1)


def free_gb():
    return shutil.disk_usage("/").free / 2**30


def curl(port, domain, timeout):
    out = subprocess.run(
        ["curl", "-q", "--noproxy", "*", "-sS", "-o", "/dev/null", "-D", "-", "--max-time", str(timeout),
         "-H", f"Host: {domain}", "-w", "\n%{http_code} %{time_starttransfer}", f"http://127.0.0.1:{port}/"],
        capture_output=True, text=True,
    )
    lines = out.stdout.strip().splitlines()
    code, ttfb = (lines[-1].split() + ["0", "0"])[:2] if lines else ("000", "0")
    headers = {}
    for line in lines[:-1]:
        name, sep, value = line.partition(":")
        if sep:
            headers[name.strip().lower()] = value.strip()
    return {"status": int(code), "ttfb_s": float(ttfb), "outcome": headers.get("x-edge-request-outcome"),
            "request_id": headers.get("x-wasmer-request-id") or headers.get("x-edge-request-id"),
            "instance_id": headers.get("x-edge-instance-id"), "curl_error": out.stderr.strip()[-300:] or None}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--filter", action="append", default=[])
    parser.add_argument("--timeout", type=int, default=150)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    state = Path(os.environ.get("EDGE_STATE", "/var/lib/semantic.home-semantic/node/edge-state"))
    node = json.loads((state / "node.json").read_text())
    index = json.loads((state / "index.json").read_text())
    cache = Path(os.environ.get("EDGE_DATA", state / "data")) / "compiler_cache"
    args.output.parent.mkdir(parents=True, exist_ok=True)
    seen = set()
    with args.output.open("a") as out:
        for label, case in sorted(index["cases"].items()):
            if args.filter and not any(p in label or fnmatchcase(label, p) for p in args.filter):
                continue
            if free_gb() < 10:
                raise SystemExit("stopping: less than 10 GB free on /")
            domain = f"{case['slug']}.edge.localhost"
            before = du_mb(cache)
            log_offset = os.path.getsize(node["log"])
            first = curl(node["http_port"], domain, args.timeout)
            second = curl(node["http_port"], domain, 30)
            with open(node["log"], errors="replace") as handle:
                handle.seek(log_offset)
                excerpt = [ANSI.sub("", line).rstrip() for line in handle]
            compile_ms = [int(m) for line in excerpt for m in re.findall(r"elapsed_milliseconds=(\d+)", line)]
            errors = [line[:400] for line in excerpt if " ERROR " in line or "panicked" in line][:5]
            row = {
                "case": label, "domain": domain, "package": case["package_id"],
                "shared_package": case["package_sha256"] in seen,
                "first": first, "warm": second, "compile_ms": compile_ms,
                "cache_growth_mb": round(du_mb(cache) - before, 1), "errors": errors,
                "free_gb": round(free_gb(), 1), "t": time.time(),
            }
            seen.add(case["package_sha256"])
            out.write(json.dumps(row) + "\n")
            out.flush()
            print(f"{label}: {first['status']} {first['outcome']} ttfb={first['ttfb_s']:.2f}s warm={second['status']} "
                  f"{second['ttfb_s']*1000:.0f}ms compile={sum(compile_ms)}ms cache+{row['cache_growth_mb']}MB", flush=True)
            # Free the instance so the next case starts from the same state.
            subprocess.run(["curl", "-q", "--noproxy", "*", "-s", "-o", "/dev/null", "--max-time", "10",
                            "-H", f"Host: {domain}", "-H", "x-edge-purge-instances: 1", f"http://127.0.0.1:{node['http_port']}/"])


if __name__ == "__main__":
    main()
