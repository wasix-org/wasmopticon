#!/usr/bin/env python3
"""Open-loop PHPix table diagnostic with per-request latency and cgroup samples."""

import csv
import collections
import glob
import json
import os
import pathlib
import subprocess
import sys
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import density


RATES = tuple(int(value) for value in os.environ.get("TABLEMAX_RATES", "200,600").split(","))
SECONDS = int(os.environ.get("TABLEMAX_SECONDS", "15"))
REST = int(os.environ.get("TABLEMAX_REST", "5"))
WORKERS = int(os.environ.get("TABLEMAX_WORKERS", "256"))
WARM_RATE = int(os.environ.get("TABLEMAX_WARM_RATE", "200"))
WARM_SECONDS = int(os.environ.get("TABLEMAX_WARM_SECONDS", "10"))
MARKER = b"PHP code tester Sandbox Online"
VERSION = b"PHP Version\t=>\t8.4."


def read_cpu():
    return {
        key: int(value)
        for key, value in (line.split() for line in (density.CG / "cpu.stat").read_text().splitlines())
    }


def check(name, sequence, deadline):
    started = time.monotonic()
    req = urllib.request.Request(
        f"http://127.0.0.1:{density.BASE + 80}/?bench={sequence}",
        headers={"Host": name + ".edge.localhost", "Cache-Control": "no-cache"},
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as response:
            body = response.read()
            status = response.status
            instance = response.headers.get("x-edge-instance-id", "")
        ok = status == 200 and MARKER in body and VERSION in body and b"Random number" in body
        error = "" if ok else "wrong status or body"
    except Exception as exc:
        status, instance, ok, error = 0, "", False, str(exc)[:160]
    ended = time.monotonic()
    return (sequence, name, round(deadline, 6), round(started, 6),
            round(ended, 6), status, instance, int(ok), error)


def memory_sampler(stop, rows):
    while not stop.is_set():
        rows.append((time.monotonic(), int((density.CG / "memory.current").read_text())))
        stop.wait(0.5)


def thread_snapshot(label):
    pid = int((density.STATE / "node.pid").read_text())
    names = collections.Counter()
    for path in glob.glob(f"/proc/{pid}/task/*/comm"):
        try:
            names[pathlib.Path(path).read_text().strip()] += 1
        except FileNotFoundError:
            pass
    mem = {
        key: int(value)
        for key, value in (line.split()[:2] for line in (density.CG / "memory.stat").read_text().splitlines())
    }
    memfd = 0
    for path in glob.glob(f"/proc/{pid}/fd/*"):
        try:
            memfd += "memfd:wasixv2-image" in os.readlink(path)
        except OSError:
            pass
    return {"t": time.time(), "label": label, "pid": pid,
            "threads": sum(names.values()), "thread_names": names,
            "image_memfd_fds": memfd, "memory_current": int((density.CG / "memory.current").read_text()),
            "anon": mem.get("anon"), "file": mem.get("file"), "shmem": mem.get("shmem")}


def thread_sampler(stop, out, phase):
    with (out / "thread-timeline.jsonl").open("w") as handle:
        while not stop.is_set():
            try:
                handle.write(json.dumps(thread_snapshot(phase[0])) + "\n")
                handle.flush()
            except FileNotFoundError:
                break
            stop.wait(1)


def phase(names, rate, out, writer):
    if os.environ.get("TABLEMAX_CLIENT", "node") == "node":
        return node_phase(names, rate, out, writer)
    # Absolute deadlines are submitted independently of response completion.
    count = rate * SECONDS
    origin = time.monotonic() + 0.1
    cpu_before = read_cpu()
    mem_rows = []
    stop = threading.Event()
    sampler = threading.Thread(target=memory_sampler, args=(stop, mem_rows), daemon=True)
    sampler.start()
    futures = []
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        for sequence in range(count):
            target = origin + sequence / rate
            time.sleep(max(0, target - time.monotonic()))
            for name in names:
                futures.append(pool.submit(check, name, sequence, target))
        rows = [future.result() for future in futures]
    stop.set()
    sampler.join()
    cpu_after = read_cpu()
    end = time.monotonic()
    with (out / f"requests-{rate}.csv").open("w", newline="") as handle:
        csv_writer = csv.writer(handle)
        csv_writer.writerow(("sequence", "router", "deadline", "started", "ended", "status", "instance", "ok", "error"))
        csv_writer.writerows(rows)
    with (out / f"memory-{rate}.csv").open("w", newline="") as handle:
        csv_writer = csv.writer(handle)
        csv_writer.writerow(("monotonic", "memory_current"))
        csv_writer.writerows(mem_rows)
    latency = sorted(row[4] - row[2] for row in rows)
    queue = sorted(row[3] - row[2] for row in rows)
    quantile = lambda values, fraction: round(values[min(len(values) - 1, int(fraction * len(values)))], 6)
    result = {
        "event": "phase", "rate_per_router": rate, "routers": len(names),
        "planned": count * len(names), "completed": len(rows),
        "correct": sum(row[7] for row in rows), "deadline_span_s": SECONDS,
        "total_elapsed_s": round(end - origin, 3),
        "throughput_rps": round(len(rows) / (end - origin), 2),
        "cpu_seconds": round((cpu_after["usage_usec"] - cpu_before["usage_usec"]) / 1e6, 3),
        "cpu_cores": round((cpu_after["usage_usec"] - cpu_before["usage_usec"]) / 1e6 / (end - origin), 3),
        "p50_s": quantile(latency, 0.5), "p95_s": quantile(latency, 0.95),
        "p99_s": quantile(latency, 0.99), "max_s": round(latency[-1], 6),
        "client_queue_p99_s": quantile(queue, 0.99),
        "memory_current_max_bytes": max(value for _, value in mem_rows),
        "memory_after": density.sample(f"after_{rate}"),
    }
    writer(result)
    return result


def node_phase(names, rate, out, writer):
    mem_rows = []
    stop = threading.Event()
    sampler = threading.Thread(target=memory_sampler, args=(stop, mem_rows), daemon=True)
    cpu_before = read_cpu()
    sampler.start()
    try:
        process = subprocess.run(
            [os.environ.get("TABLEMAX_NODE", "node"),
             str(pathlib.Path(__file__).with_name("tablemax_client.js")),
             str(out / f"requests-{rate}.csv"), str(density.BASE + 80),
             str(rate), str(SECONDS), *names],
            capture_output=True, text=True, timeout=SECONDS + 120,
        )
    finally:
        stop.set()
        sampler.join()
    if process.returncode:
        raise RuntimeError(process.stderr[-1000:])
    cpu_after = read_cpu()
    result = json.loads(process.stdout)
    with (out / f"memory-{rate}.csv").open("w", newline="") as handle:
        csv_writer = csv.writer(handle)
        csv_writer.writerow(("monotonic", "memory_current"))
        csv_writer.writerows(mem_rows)
    result.update({
        "event": "phase", "rate_per_router": rate, "routers": len(names),
        "deadline_span_s": SECONDS,
        "cpu_seconds": round((cpu_after["usage_usec"] - cpu_before["usage_usec"]) / 1e6, 3),
        "cpu_cores": round((cpu_after["usage_usec"] - cpu_before["usage_usec"]) / 1e6
                           / result["total_elapsed_s"], 3),
        "memory_current_max_bytes": max(value for _, value in mem_rows),
        "memory_after": density.sample(f"after_{rate}"),
    })
    writer(result)
    return result


def warm_node_load(names, out, writer):
    process = subprocess.run(
        [os.environ.get("TABLEMAX_NODE", "node"),
         str(pathlib.Path(__file__).with_name("tablemax_client.js")),
         str(out / "requests-warm.csv"), str(density.BASE + 80),
         str(WARM_RATE), str(WARM_SECONDS), *names],
        capture_output=True, text=True, timeout=WARM_SECONDS + 120,
    )
    if process.returncode:
        raise RuntimeError(process.stderr[-1000:])
    result = json.loads(process.stdout)
    result.update({"event": "warm_traffic", "rate_per_router": WARM_RATE,
                   "seconds": WARM_SECONDS, "memory_after": density.sample("after_warm_traffic")})
    writer(result)
    if result["correct"] != result["planned"]:
        raise RuntimeError("warm traffic had wrong responses")


def main():
    if len(sys.argv) != 4:
        raise SystemExit("usage: tablemax_load.py TAG ROUTERS REPEAT")
    tag, count, repeat = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
    if count not in (1, 4) or repeat < 1:
        raise SystemExit("ROUTERS must be 1 or 4; REPEAT must be positive")
    assert int((density.CG / "memory.max").read_text()) == 4 * 1024**3
    assert int((density.CG / "memory.swap.max").read_text()) == 0
    out = pathlib.Path(os.environ["TABLEMAX_OUT"]).resolve()
    out.mkdir(parents=True, exist_ok=True)
    names = [f"density-php-{i:03d}" for i in range(count)]
    summary = out / "summary.jsonl"
    with summary.open("w") as handle:
        def write(row):
            handle.write(json.dumps(row) + "\n")
            handle.flush()
        write({"event": "config", "tag": tag, "count": count, "repeat": repeat,
               "rates_per_router": RATES, "seconds": SECONDS, "rest_s": REST,
               "workers": WORKERS, "client": os.environ.get("TABLEMAX_CLIENT", "node"),
               "warm_rate_per_router": WARM_RATE, "warm_seconds": WARM_SECONDS,
               "webc_sha256": os.environ["TABLEMAX_WEBC_SHA256"],
               "edge_binary_sha256": json.loads((density.STATE / "node.json").read_text())["edge_bin_sha256"]})
        for name in names:
            density.upsert(name, density.SOURCES["php"])
        with ThreadPoolExecutor(max_workers=count) as pool:
            warm = list(pool.map(density.request, names))
        write({"event": "warm", "responses": warm})
        if not all(row["ok"] and MARKER.decode() in row.get("body_preview", "") for row in warm):
            raise RuntimeError("warm request failed")
        time.sleep(8)
        write({"event": "baseline", "sample": density.sample("settled")})
        timeline = os.environ.get("TABLEMAX_TIMELINE") == "1"
        monitor_stop, monitor_phase = threading.Event(), ["warm"]
        monitor = None
        if timeline:
            monitor = threading.Thread(target=thread_sampler,
                                       args=(monitor_stop, out, monitor_phase), daemon=True)
            monitor.start()
        if os.environ.get("TABLEMAX_CLIENT", "node") == "node":
            warm_node_load(names, out, write)
            time.sleep(REST)
        for rate in RATES:
            monitor_phase[0] = f"load_{rate}"
            result = phase(names, rate, out, write)
            if result["correct"] != result["planned"]:
                print(f"{rate}/router: {result['correct']}/{result['planned']} correct", file=sys.stderr)
            time.sleep(REST)
        if timeline:
            monitor_phase[0] = "drain"
            origin = time.monotonic()
            for delay in (0, 1, 5, 12, 25, 40):
                time.sleep(max(0, origin + delay - time.monotonic()))
                write({"event": "drain", "delay_s": delay,
                       "threads": thread_snapshot(f"drain_{delay}"),
                       "sample": density.sample(f"drain_{delay}")})
            write({"event": "post_drain_check", "response": density.request(names[0])})
            monitor_stop.set()
            monitor.join()
    print(summary)


if __name__ == "__main__":
    main()
