#!/usr/bin/env python3
"""One-class Docker density ramp for the four Edge density fixtures."""

import argparse
import concurrent.futures
import json
import os
import pathlib
import re
import shlex
import subprocess
import time
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[4]
INDEX = (ROOT / "static/static-web-server/site/index.html").read_bytes()
STEPS = {
    "sws": "64,128,256,320,336,384",
    "flask": "32,64,96,128,144",
    "fastify": "32,52,96,128,192,256",
    "phpix": "32,64,128,192,256,320",
}
IMAGES = {
    "sws": "wasmopticon-density-sws:local",
    "flask": "wasmopticon-density-flask:local",
    "fastify": "wasmopticon-density-fastify:local",
    "phpix": "php:8.4-alpine@sha256:27dfa2ee8fca616cd19da27b5e14393f0345e531a258d19182fbb0534b17353f",
}
CAP = 4 * 1024**3


def command(args, timeout=40):
    return subprocess.run(args, check=True, text=True, capture_output=True, timeout=timeout).stdout.strip()


def number(path):
    return int(path.read_text().strip())


def stat(path, key):
    return int(re.search(rf"^{key} (\d+)$", path.read_text(), re.M).group(1))


def daemon_rss():
    pid = command(["pgrep", "-o", "dockerd"])
    return int(re.search(r"^VmRSS:\s+(\d+)", pathlib.Path(f"/proc/{pid}/status").read_text(), re.M).group(1)) * 1024


def available():
    return int(re.search(r"^MemAvailable:\s+(\d+)", pathlib.Path("/proc/meminfo").read_text(), re.M).group(1)) * 1024


def check(kind, app):
    started = time.monotonic()
    try:
        with urllib.request.urlopen(f"http://{app['ip']}:8080/", timeout=5) as response:
            body = response.read()
            if kind == "sws":
                correct = body == INDEX
            elif kind == "flask":
                correct = body == "Hello, from Flask in Wasmer Edge 🚀".encode()
            elif kind == "fastify":
                correct = body == b"Hello from Fastify on Wasmer Edge"
            else:
                correct = (
                    b"PHP code tester Sandbox Online (v4)" in body
                    and b"PHP Version" in body
                    and re.search(rb"Random number\s*=>\s*[1-9][0-9][0-9]", body) is not None
                )
            return response.status == 200 and correct, (time.monotonic() - started) * 1000
    except Exception:
        return False, (time.monotonic() - started) * 1000


def check_all(kind, apps):
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(128, len(apps))) as pool:
        return list(pool.map(lambda app: check(kind, app), apps))


def percentile95(values):
    values = sorted(values)
    return round(values[min(len(values) - 1, int(0.95 * len(values)))], 2) if values else None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kind", choices=STEPS)
    parser.add_argument("--steps", help="comma-separated cumulative instance counts")
    parser.add_argument("--out", type=pathlib.Path, required=True)
    parser.add_argument("--docker", default=os.environ.get("DOCKER_CMD", "docker"))
    parser.add_argument("--systemctl", default=os.environ.get("SYSTEMCTL_CMD", "systemctl"))
    args = parser.parse_args()
    steps = [int(x) for x in (args.steps or STEPS[args.kind]).split(",")]
    if not steps or steps != sorted(set(steps)) or steps[0] < 1:
        parser.error("--steps must contain increasing positive counts")
    docker = shlex.split(args.docker)
    systemctl = shlex.split(args.systemctl)
    label = f"wasmopticon-density-{os.getpid()}"
    slice_name = f"wasmopticon-density-{os.getpid()}.slice"
    args.out.parent.mkdir(parents=True, exist_ok=True)
    apps = []
    group = None

    def snapshot():
        return {
            "slice_MiB": round(number(group / "memory.current") / 2**20, 2),
            "daemon_RSS_MiB": round(daemon_rss() / 2**20, 2),
            "host_available_MiB": round(available() / 2**20, 2),
        }

    def start(index):
        name = f"{label}-{index}"
        cmd = docker + [
            "run", "-d", "--name", name, "--label", f"wasmopticon-density={label}",
            "--cgroup-parent", slice_name, "--cpuset-cpus", "0-3",
            "--memory", "256m", "--memory-swap", "256m", "--pids-limit", "64",
        ]
        if args.kind == "phpix":
            cmd += ["-v", f"{ROOT / 'php/php-starter-suite/app/index.php'}:/app/index.php:ro"]
        cmd.append(IMAGES[args.kind])
        if args.kind == "phpix":
            cmd += ["php", "-S", "0.0.0.0:8080", "-t", "/app"]
        container_id = command(cmd)
        inspect = command(docker + ["inspect", "--format", "{{.State.Pid}} {{.NetworkSettings.Networks.bridge.IPAddress}}", name])
        pid, ip = inspect.split()
        cgroup = pathlib.Path("/sys/fs/cgroup") / pathlib.Path(f"/proc/{pid}/cgroup").read_text().split("::", 1)[1].strip().lstrip("/")
        return {"name": name, "id": container_id, "ip": ip, "cgroup": cgroup}

    def over_budget(sample):
        return sample["slice_MiB"] + sample["daemon_RSS_MiB"] >= 0.92 * 4096 or sample["host_available_MiB"] < 4608

    try:
        command(systemctl + ["set-property", "--runtime", slice_name, "MemoryMax=4G", "MemorySwapMax=0"])
        for target in steps:
            for begin in range(len(apps), target, 8):
                with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
                    apps.extend(pool.map(start, range(begin, min(begin + 8, target))))
                group = apps[0]["cgroup"].parent
                if over_budget(snapshot()) or stat(group / "memory.events", "oom_kill"):
                    break
            if len(apps) != target or over_budget(snapshot()) or stat(group / "memory.events", "oom_kill"):
                print(json.dumps({"kind": args.kind, "target": target, "partial_count": len(apps), "stop": "budget_during_creation"}), flush=True)
                break
            time.sleep(8)
            ready = check_all(args.kind, apps)
            if sum(ok for ok, _ in ready) != target:
                time.sleep(2)
                ready = check_all(args.kind, apps)
            before = snapshot()
            cpu_before = stat(group / "cpu.stat", "usage_usec")
            started = time.monotonic()
            rounds = []
            for tick in range(6):
                rounds.append(check_all(args.kind, apps))
                time.sleep(max(0, 2 - (time.monotonic() - started - 2 * tick)))
            elapsed = time.monotonic() - started
            after = snapshot()
            latencies = [ms for batch in rounds for ok, ms in batch if ok]
            row = {
                "kind": args.kind, "target": target, "count": len(apps),
                "ready": sum(ok for ok, _ in ready), "requests_ok": len(latencies),
                "requests_total": sum(map(len, rounds)), "p95_ms": percentile95(latencies),
                "cpu_core_equivalent": round((stat(group / "cpu.stat", "usage_usec") - cpu_before) / 1e6 / elapsed, 3),
                "idle": before, "loaded": after, "oom_kill": stat(group / "memory.events", "oom_kill"),
            }
            print(json.dumps(row), flush=True)
            with args.out.open("a") as log:
                log.write(json.dumps(row) + "\n")
            if row["ready"] != target or row["requests_ok"] != row["requests_total"] or row["oom_kill"] or over_budget(after):
                print(json.dumps({"kind": args.kind, "stop": "failure_or_budget_after_load"}), flush=True)
                break
    finally:
        containers = command(docker + ["ps", "-aq", "--filter", f"label=wasmopticon-density={label}"])
        if containers:
            command(docker + ["rm", "-f", *containers.split()], timeout=120)
        command(systemctl + ["stop", slice_name])
        command(systemctl + ["revert", slice_name])


if __name__ == "__main__":
    main()
