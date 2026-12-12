#!/usr/bin/env python3
"""Stage 3: cold-start measurement of the wasmopticon fixtures on a local Edge.

Written by an AI agent (Claude) under the direction of the repository owner.

Subcommands:
  capture   record each case's server `wasmer run` argv (edge/capture-argv)
  routers   write cs-<slug> HttpRouters with the same env/command/args the
            fixture's test.sh passes (the wasmer-edge shim's mapping)
  edge      measure C0/C1/C2/W on a dedicated node (EDGE_PORT_BASE, default
            10000) and split every cold request into phases p0..p5 from the
            node log
  cli       measure the v2 / v1 CLI baselines: process start -> first HTTP
            response, polled every 10 ms, with a cold or warm cache
  report    aggregate the JSON lines into Markdown tables

Every measurement is appended as one JSON line to --out, so a batch that
dies can be resumed with --resume (rows already present are skipped).
States (see docs/plans/2026-12-02-edge-local-suite/plan.md, stage 3):
  C0 deploy-cold  fresh --data-dir, node start, first request
  C1 node-cold    node restart, filesystem compiler_cache warm
  C2 inst-cold    x-edge-purge-instances, wait until instance-list is empty
  W  warm         instance running
"""

import argparse
import json
import os
import re
import shutil
import signal
import socket
import statistics
import subprocess
import sys
import time
import uuid
from datetime import datetime
from importlib.machinery import SourceFileLoader
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
N = Path(os.environ.get("N", "/var/lib/semantic.home-semantic/node"))
EVID = N / "evidence/edge-suite/coldstart"
ANSI = re.compile(r"\x1b\[[0-9;]*m")
GUEST_PORT = "8080"
REPRESENTATIVE = [
    "static/static-website", "static/static-web-server", "javascript/hono-edgejs",
    "javascript/next-ssr-edgejs", "python/flask-starter-suite", "python/django-starter-suite",
    "python/fastapi-http-suite", "php/php-starter-suite", "php/laravel-starter-suite",
]
# Not servers, or need a database container: excluded from cold-start runs.
EXCLUDE = {"javascript/worker-threads-edgejs", "javascript/cron-edgejs"}
EDGE_RUST_LOG = ("info,edge_runtime=debug,edge_gw=debug,edge_proxy=debug,"
                 "edge_runtime::module_loader=debug")


def free_gb():
    return shutil.disk_usage("/").free / 2**30


def check_disk(minimum=10):
    if free_gb() < minimum:
        raise SystemExit(f"stopping: less than {minimum} GB free on / ({free_gb():.1f})")


def load_argv(path):
    rows = {}
    for line in Path(path).read_text().splitlines():
        row = json.loads(line)
        rows.setdefault(row["case"], row)
    return rows


def select(cases, filters, representative):
    out = []
    for case in cases:
        if case in EXCLUDE:
            continue
        if representative and case not in REPRESENTATIVE:
            continue
        if filters and not any(f in case for f in filters):
            continue
        out.append(case)
    return out


def slug(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


# ---------------------------------------------------------------- capture

def cmd_capture(args):
    """Run each case's test.sh with edge/capture-argv as WASMER_BIN."""
    index = json.loads((Path(args.state) / "index.json").read_text())
    out = Path(args.argv)
    out.parent.mkdir(parents=True, exist_ok=True)
    have = set(load_argv(out)) if out.exists() else set()
    configs = __import__("tomllib").loads((ROOT / "wasix-suite.toml").read_text())["fixtures"]
    for case in sorted(index["cases"]):
        fixture = case.split(":")[0]
        if case in have or (configs.get(fixture, {}).get("docker")) or (args.filter and not any(f in case for f in args.filter)):
            continue
        env = {**os.environ, "REAL_V2": args.v2, "RECORD_OUT": str(out), "RECORD_CASE": case}
        subprocess.run([sys.executable, str(ROOT / "wasix-suite.py"), "--v2", str(HERE / "capture-argv"),
                        "--filter", case, "--retry-on-timeout", "0", "--registry-dir", args.registry_dir,
                        "--output", str(EVID / "capture-tmp")], env=env, cwd=ROOT, timeout=180,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    shutil.rmtree(EVID / "capture-tmp", ignore_errors=True)
    print(f"{len(load_argv(out))} cases recorded in {out}")


# ---------------------------------------------------------------- routers

def parse_run(argv, shim):
    """Parse `wasmer run` argv like clap: flags may follow the package; `--` ends them.

    (The shim's own parse() stops at the first positional, which breaks the
    php/* fixtures that put the package first.)"""
    flags, positional, i = {}, [], 0
    while i < len(argv):
        item = argv[i]
        if item == "--":
            positional.extend(argv[i + 1:])
            break
        if item.startswith("-") and "=" in item and item.split("=", 1)[0] in shim.VALUE_FLAGS:
            name, value = item.split("=", 1)
            flags.setdefault(name, []).append(value)
        elif item in shim.VALUE_FLAGS:
            flags.setdefault(item, []).append(argv[i + 1])
            i += 1
        elif item.startswith("--net="):
            # Network rules have no router equivalent (as in the shim); never pass them as guest args.
            flags.setdefault("--net", []).append(item.split("=", 1)[1])
        elif item in shim.BOOL_FLAGS:
            flags.setdefault(item, []).append(True)
        elif item.startswith("-") and not positional:
            raise SystemExit(f"unsupported flag {item}")
        else:
            positional.append(item)
        i += 1
    return flags, positional[0], positional[1:]


def edge_env_and_spawn(rec, index):
    """Map a recorded `wasmer run` argv to an HttpRouter spawn, like the shim."""
    shim = SourceFileLoader("wasmer_edge_shim", str(HERE / "wasmer-edge")).load_module()
    flags, package, cli_args = parse_run(rec["argv"][1:], shim)
    package_path = Path(rec["cwd"]) / package
    sha = shim.sha256(package_path)
    package_id = index["webc"][sha]
    app_env = next((c["app_env"] for c in index["cases"].values() if c["package_sha256"] == sha), {})
    port = rec["PORT"]
    env = dict(app_env)
    for item in flags.get("--env", []) + flags.get("-e", []):
        key, _, value = item.partition("=")
        if port and value == port:
            value = GUEST_PORT  # the guest listens where test.sh told it; keep it fixed on Edge
        if key not in shim.BIND_KEYS and re.search(r"\b(127\.0\.0\.1|localhost)\b", value):
            value = re.sub(r"\b(127\.0\.0\.1|localhost)\b", os.environ.get("EDGE_HOST_ALIAS", "10.0.2.2"), value)
        env[key] = value
    # Each --volume/--mapdir/--dir becomes a fresh shared volume (Edge creates its
    # directory on first mount): the test's host directories are gone after capture.
    guests = [v.split(":", 1)[1] for v in flags.get("--volume", [])]
    guests += [v.split(":", 1)[0] for v in flags.get("--mapdir", [])] + flags.get("--dir", [])
    volumes = [{"name": f"host{i}", "source": {"shared": {"id": str(uuid.uuid4())}}, "mounts": [{"mount_path": g}]}
               for i, g in enumerate(guests)]
    spawn = {"source": package_id, "capabilities": {
        **({"fs": {"volumes": volumes}} if volumes else {}),
        "web_gateway": {"expose_detailed_errors": True},
        "wasi": {"env_vars": [{"name": k, "value": v} for k, v in env.items()], **({"cli_args": cli_args} if cli_args else {})},
    }}
    if entry := (flags.get("--entrypoint") or [None])[0]:
        spawn["command"] = entry
    return spawn, package_path, sha


def cmd_routers(args):
    state = Path(args.state)
    index = json.loads((state / "index.json").read_text())
    rows = load_argv(args.argv)
    routers = state / "routers"
    routers.mkdir(exist_ok=True)
    mapping = {}
    for case in select(rows, args.filter, False):
        spawn, package, sha = edge_env_and_spawn(rows[case], index)
        name = ("cs-" + slug(case))[:60].strip("-")
        entity = {"kind": "wasmer.io/HttpRouter.v1alpha1", "meta": {"name": name},
                  "spec": {"domains": [f"{name}.edge.localhost"], "routes": [{"handler": {"spawn": spawn}}]}}
        (routers / f"{name}.yaml").write_text(yaml.safe_dump(entity, sort_keys=False))
        mapping[case] = {"router": name, "domain": f"{name}.edge.localhost", "package": str(package), "sha256": sha}
    (state / "cs-routers.json").write_text(json.dumps(mapping, indent=2) + "\n")
    print(f"wrote {len(mapping)} cs-* routers to {routers}")



# ---------------------------------------------------------------- node

class Node:
    """A dedicated Edge node for cold-start runs (not node.sh: it needs its own
    config overrides, fresh data dirs for C0, and restarts per sample)."""

    def __init__(self, args):
        self.bin = args.edge_bin
        self.state = Path(args.state)
        self.base = args.port_base
        self.port = self.base + 80
        self.cpus = args.edge_cpus
        self.idle_ttl = args.idle_ttl
        self.memory_max = args.memory_max
        import hashlib
        with open(self.bin, "rb") as handle:
            self.sha = hashlib.file_digest(handle, "sha256").hexdigest()[:16]
        self.logs = EVID / "node"
        self.logs.mkdir(parents=True, exist_ok=True)
        self.proc = None
        self.log = None
        self.api_env = {**os.environ, "EDGE_NODEAPI_ENDPOINT": f"http://127.0.0.1:{self.base + 51}",
                        "EDGE_NODEAPI_TOKEN": "x", "EDGE_NODEAPI_SERVER": "127.0.0.1"}

    def render(self, data):
        if not (self.state / "auth.pub").exists():
            subprocess.run(["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048",
                            "-out", str(self.state / "auth.key")], check=True, capture_output=True)
            subprocess.run(["openssl", "pkey", "-in", str(self.state / "auth.key"), "-pubout",
                            "-out", str(self.state / "auth.pub")], check=True)
        key = "".join("      " + line for line in open(self.state / "auth.pub"))
        text = (HERE / "platform.yaml.in").read_text().replace("@AUTH_KEY@\n", key)
        text = text.replace("@STATE@", str(self.state)).replace("@DATA@", str(data))
        config = yaml.safe_load(text)
        # Scale to zero quickly so C2 is a real idle wake-up, not a purge.
        config["http_gateway"]["reuse_instance_ttl_secs"] = 1
        config["http_gateway"]["reuse_last_instance_ttl_secs"] = self.idle_ttl
        path = self.state / "platform-cs.yaml"
        path.write_text(yaml.safe_dump(config, sort_keys=False))
        return path

    def start(self, data):
        check_disk()
        data = Path(data)
        data.mkdir(parents=True, exist_ok=True)
        config = self.render(data)
        self.log = self.logs / f"node-{datetime.now().strftime('%Y%m%dT%H%M%S%f')}.log"
        pidfile = self.state / "node.pid"
        pidfile.unlink(missing_ok=True)
        # Own memory-capped systemd scope, like node.sh: a runaway node is
        # OOM-killed alone. sh writes the edge pid before exec.
        prefix = ["sudo", "-n", "systemd-run", "--scope", "-q", f"--uid={os.getuid()}", f"--gid={os.getgid()}",
                  "-p", f"MemoryMax={self.memory_max}", "-p", "MemorySwapMax=0", "env",
                  f"PATH={os.environ['PATH']}", f"HOME={os.environ.get('HOME', '/tmp')}", f"RUST_LOG={EDGE_RUST_LOG}"]
        if self.cpus:
            prefix += ["taskset", "-c", self.cpus]
        b = self.base
        started = time.time()
        self.proc = subprocess.Popen(
            [*prefix, "sh", "-c", 'echo $$ >"$0"; exec "$@"', str(pidfile),
             self.bin, "run", "--dev", "--data-dir", str(data), "-c", str(config), "--insecure-skip-auth",
             "--http-port", str(self.port), "--https-port", str(b + 443), "--ssh-port", str(b + 22),
             "--dns-port", str(b + 53), "--api-http-port", str(b + 50), "--api-grpc-port", str(b + 51)],
            cwd=data, stdout=open(self.log, "w"), stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
        while True:
            if self.proc.poll() is not None:
                raise SystemExit(f"edge exited during startup; see {self.log}")
            if pidfile.exists() and pidfile.read_text().strip():
                try:
                    socket.create_connection(("127.0.0.1", self.port), timeout=0.2).close()
                    break
                except OSError:
                    pass
            if time.time() - started > 120:
                raise SystemExit("edge not listening after 120 s")
            time.sleep(0.01)
        self.pid = int(pidfile.read_text())
        return time.time() - started

    def rss_mb(self):
        try:
            for line in open(f"/proc/{self.pid}/status"):
                if line.startswith("VmRSS:"):
                    return round(int(line.split()[1]) / 1024, 1)
        except (OSError, AttributeError):
            return None

    def rss_detail(self):
        """RssAnon / RssFile in MB: separates heap and guest memory from mmapped artifacts and webcs."""
        out = {}
        try:
            for line in open(f"/proc/{self.pid}/status"):
                key = line.split(":")[0]
                if key in ("RssAnon", "RssFile", "RssShmem", "VmHWM"):
                    out[key] = round(int(line.split()[1]) / 1024, 1)
        except (OSError, AttributeError):
            pass
        return out

    def stop(self):
        if self.proc and self.proc.poll() is None:
            try:
                os.kill(self.pid, signal.SIGTERM)
            except (OSError, AttributeError):
                pass
            try:
                self.proc.wait(30)
            except subprocess.TimeoutExpired:
                os.kill(self.pid, signal.SIGKILL)
                self.proc.wait()
        self.proc = None
        if self.log and self.log.exists():
            subprocess.run(["zstd", "-q", "--rm", "-f", str(self.log)])

    def instances(self, source=None):
        out = subprocess.run([self.bin, "api", "workload", "instance-list", "--json"], env=self.api_env,
                             capture_output=True, text=True)
        try:
            rows = json.loads(out.stdout)
        except ValueError:
            return None
        return [r for r in rows if not source or source in (r.get("source") or "")]

    def wait_idle(self, source, timeout=60):
        """Wait until no instance of `source` is left (scale-to-zero)."""
        started = time.time()
        while time.time() - started < timeout:
            rows = self.instances(source)
            if rows == []:
                return time.time() - started
            if rows is None and self.proc and self.proc.poll() is not None:
                raise RuntimeError(f"edge node exited (rc={self.proc.returncode}) while waiting for {source} to idle; see {self.log}")
            time.sleep(0.25)
        raise RuntimeError(f"instances of {source} still alive after {timeout}s (last instance-list: {rows!r})"[:2000])

    def purge_memory(self):
        subprocess.run([self.bin, "api", "module", "purge-cache", "--memory", "--local"], env=self.api_env,
                       capture_output=True)


# ---------------------------------------------------------------- client

def request(port, host, path="/", timeout=300, headers=()):
    """One HTTP/1.1 request on a fresh connection; wall-clock send and first byte."""
    sock = socket.socket()
    sock.settimeout(timeout)
    t_connect = time.time()
    sock.connect(("127.0.0.1", port))
    payload = f"GET {path} HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n"
    payload += "".join(f"{k}: {v}\r\n" for k, v in headers) + "\r\n"
    t_send = time.time()
    sock.sendall(payload.encode())
    first = sock.recv(65536)
    t_first = time.time()
    data = first
    while b"\r\n\r\n" not in data and len(data) < 1 << 20:
        chunk = sock.recv(65536)
        if not chunk:
            break
        data += chunk
    sock.close()
    head = data.split(b"\r\n\r\n", 1)[0].decode("latin-1").split("\r\n")
    status = int(head[0].split()[1]) if head and head[0].startswith("HTTP/") else 0
    hdrs = {}
    for line in head[1:]:
        k, _, v = line.partition(":")
        hdrs[k.strip().lower()] = v.strip()
    return {"t_connect": t_connect, "t_send": t_send, "t_first": t_first, "ttfb": t_first - t_send,
            "status": status, "outcome": hdrs.get("x-edge-request-outcome"),
            "request_id": hdrs.get("x-wasmer-request-id"), "instance_id": hdrs.get("x-edge-instance-id"),
            "instance_started_at": hdrs.get("x-edge-instance-started-at")}


# ---------------------------------------------------------------- phases

TS = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d+)Z\s+(\w+)\s+(.*)$")


def read_log(path, offset):
    events = []
    with open(path, errors="replace") as handle:
        handle.seek(offset)
        for line in handle:
            m = TS.match(ANSI.sub("", line))
            if m:
                ts = datetime.fromisoformat(m.group(1) + "+00:00").timestamp()
                events.append((ts, m.group(3)))
    return events


def phases(events, r, package_id):
    """Split one cold request into p0..p5 from the node log.

    Markers (first match after the client send):
      A  binpkg_loader "resolved root package id=<pkg>"
      C  reusable_instance_manager "starting reusable instance" (spin-up start)
      D  first line inside run{instance_id=<id>}   (the instance's run task)
      F  "started instance"   (== instance created_at, x-edge-instance-started-at)
      G  socket_manager "proxy socket connected" after F (guest is listening)
    p0 = send->A  gateway, routing, domain lookup
    p1 = A->C     package resolve
    p2 = C->D     spin-up before run{}: per-instance package/filesystem preparation
    p3 = D->F     module load_or_compile (from memory, fs or compiler) + instance create
    p4 = F->G     guest init until it listens (interpreter boot, imports, app start)
    p5 = G->first byte  first request through the guest
    The phases are contiguous, so they sum to the TTFB by construction; the
    join is checked against x-edge-instance-started-at (F) instead.
    """
    name = package_id.split("@")[0]
    iid = r.get("instance_id") or "?"
    t0, t1 = r["t_send"], r["t_first"]
    ev = [(t, x) for t, x in events if t >= t0 - 0.002]

    def first(pred, after=None):
        for t, x in ev:
            if (after is None or t >= after) and pred(x):
                return t, x
        return None, None

    a, _ = first(lambda x: "resolved root package" in x and name in x)
    b, bx = first(lambda x: re.search(r"resolved (cached )?binary package", x) and name in x)
    c, _ = first(lambda x: "starting reusable instance" in x and name in x)
    if c is None:
        return {"cold": False}
    d, _ = first(lambda x: f'instance_id="{iid}"' in x, c)
    f, _ = first(lambda x: "started instance" in x and name in x, c)
    g, _ = first(lambda x: "proxy socket connected" in x, f)
    a = a if a is not None and a <= c else c
    out = {"cold": True}
    marks = [t0, a, c, d, f, g, t1]
    if any(m is None for m in marks) or any(y < x - 0.0005 for x, y in zip(marks, marks[1:])):
        out["join_error"] = f"missing or unordered markers {[None if m is None else round(m - t0, 4) for m in marks]}"
        return out
    for i, key in enumerate(["p0", "p1", "p2", "p3", "p4", "p5"]):
        out[key] = round(marks[i + 1] - marks[i], 4)
    out["sum_err"] = round(abs(sum(out[k] for k in ("p0", "p1", "p2", "p3", "p4", "p5")) - r["ttfb"]) / r["ttfb"], 4)
    if bx:
        m = re.search(r"duration_ms=(\d+)", bx)
        out["resolve_ms"] = int(m.group(1)) if m else None
        out["resolve_cached"] = "cached binary" in bx
    compiles = [(t, int(m.group(1))) for t, x in ev for m in [re.search(r"module compilation succeeded.*elapsed_milliseconds=(\d+)", x)] if m]
    out["compile_ms_p3"] = sum(ms for t, ms in compiles if d <= t <= f)
    out["compile_ms_p4"] = sum(ms for t, ms in compiles if f <= t <= g)
    out["cache_miss_p3"] = sum(1 for t, x in ev if d <= t <= f and "module not found in cache" in x)
    out["cache_miss_p4"] = sum(1 for t, x in ev if f <= t <= g and "module not found in cache" in x)
    out["connect_failures"] = sum(1 for t, x in ev if f <= t <= g and "connection attempt failed" in x)
    gout, _ = first(lambda x: "logging::tracing" in x and f"instance={iid}" in x, f)
    out["first_guest_output"] = round(gout - f, 4) if gout and gout <= g else None
    if r.get("instance_started_at"):
        hdr = datetime.fromisoformat(r["instance_started_at"].rstrip("Z")[:26] + "+00:00").timestamp()
        out["join_skew_ms"] = round((f - hdr) * 1000, 2)
    return out


# ---------------------------------------------------------------- edge runs

def done_keys(out):
    keys = set()
    if Path(out).exists():
        for line in Path(out).read_text().splitlines():
            row = json.loads(line)
            keys.add((row["case"], row["state"], row["rep"]))
    return keys


def emit(out, row):
    with open(out, "a") as handle:
        handle.write(json.dumps(row) + "\n")
    p = {k: row.get(k) for k in ("p0", "p1", "p2", "p3", "p4", "p5")}
    ttfb = row.get("ttfb")
    print(f"{row['case']} {row['state']}#{row['rep']} status={row.get('status')} "
          f"ttfb={ttfb if ttfb is None else round(ttfb, 3)} {p if row.get('cold') else ''} rss={row.get('rss_mb')}",
          flush=True)


def edge_request(node, case, info, package_id, state, rep, out, **extra):
    offset = os.path.getsize(node.log)
    try:
        r = request(node.port, info["domain"])
    except OSError as error:
        r = {"error": str(error), "status": 0, "ttfb": None}
    time.sleep(0.3)  # let the guest/socket log lines land
    row = {"case": case, "state": state, "rep": rep, "t": time.time(), **r, **extra}
    if r.get("status"):
        row.update(phases(read_log(node.log, offset), r, package_id))
    row["edge_sha256"] = node.sha
    row["rss_mb"] = node.rss_mb()
    row["rss_detail"] = node.rss_detail()
    row["free_gb"] = round(free_gb(), 1)
    emit(out, row)
    return row


def cmd_edge(args):
    state = Path(args.state)
    mapping = json.loads((state / "cs-routers.json").read_text())
    index = json.loads((state / "index.json").read_text())
    pkg = {c: index["webc"][mapping[c]["sha256"]] for c in mapping}
    cases = select(sorted(mapping), args.filter, args.representative)
    done = done_keys(args.out)
    node = Node(args)
    states = set(args.states.split(","))
    try:
        if "C0" in states:
            for rep in range(args.n0):
                for case in cases:
                    if (case, "C0", rep) in done:
                        continue
                    check_disk()
                    data = EVID / "c0-data" / f"{slug(case)}-{rep}"
                    shutil.rmtree(data, ignore_errors=True)
                    startup = node.start(data)
                    rss0 = node.rss_mb()
                    edge_request(node, case, mapping[case], pkg[case], "C0", rep, args.out,
                                 node_startup_s=round(startup, 3), rss_idle_mb=rss0)
                    node.stop()
                    cache = data / "compiler_cache"
                    size = sum(p.stat().st_size for p in cache.rglob("*") if p.is_file()) if cache.exists() else 0
                    with open(args.out, "a") as handle:
                        handle.write(json.dumps({"case": case, "state": "C0-cache", "rep": rep,
                                                 "compiler_cache_mb": round(size / 1e6, 1)}) + "\n")
                    shutil.rmtree(data, ignore_errors=True)
        warm_data = state / "data-c1"
        if states & {"C1", "C2", "W"}:
            # Fill the filesystem compiler cache once (not recorded).
            marker = warm_data / "cs-warmed.json"
            warmed = set(json.loads(marker.read_text())) if marker.exists() else set()
            todo = [c for c in cases if c not in warmed]
            if todo:
                node.start(warm_data)
                for case in todo:
                    try:
                        if request(node.port, mapping[case]["domain"])["status"]:
                            warmed.add(case)
                    except OSError:
                        pass
                node.stop()
                marker.write_text(json.dumps(sorted(warmed)))
            per_restart = -(-args.n2 // args.n1) if "C2" in states else 0
            for rep in range(args.n1):
                want = [(c, "C1", rep) for c in cases if "C1" in states]
                want += [(c, "C2", rep * per_restart + j) for c in cases for j in range(per_restart)
                         if rep * per_restart + j < args.n2]
                if all(k in done for k in want):
                    continue
                node.start(warm_data)
                rss0 = node.rss_mb()
                for case in cases:
                    # C1 is the case's first request after the restart (also when not recorded).
                    recorded = "C1" in states and (case, "C1", rep) not in done
                    edge_request(node, case, mapping[case], pkg[case], "C1" if recorded else "C1-unrecorded",
                                 rep, args.out, rss_idle_mb=rss0)
                for j in range(per_restart):
                    k = rep * per_restart + j
                    if k >= args.n2:
                        break
                    for case in cases:
                        if (case, "C2", k) in done:
                            continue
                        try:
                            idle = node.wait_idle(pkg[case].split("@")[0])
                        except RuntimeError as error:
                            emit(args.out, {"case": case, "state": "C2-idle-timeout", "rep": k, "t": time.time(),
                                            "error": str(error), "instances": node.instances(pkg[case].split("@")[0])})
                            continue
                        edge_request(node, case, mapping[case], pkg[case], "C2", k, args.out,
                                     idle_wait_s=round(idle, 2))
                if rep < args.n1 - 1 or "W" not in states:
                    node.stop()
            if "W" in states:
                if node.proc is None:
                    node.start(warm_data)
                for case in cases:
                    if (case, "W", 0) in done:
                        continue
                    domain = mapping[case]["domain"]
                    for _ in range(args.warmup):
                        request(node.port, domain)
                    samples, statuses = [], set()
                    for _ in range(args.nw):
                        r = request(node.port, domain)
                        samples.append(round(r["ttfb"], 6))
                        statuses.add(r["status"])
                    emit(args.out, {"case": case, "state": "W", "rep": 0, "t": time.time(), "status": sorted(statuses),
                                    "samples": samples, "ttfb": statistics.median(samples), "rss_mb": node.rss_mb()})
    finally:
        node.stop()


# ---------------------------------------------------------------- CLI baselines

def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def poll_ready(port, proc, started, timeout):
    """Poll GET / every 10 ms; return (time of first response byte, status)."""
    while time.time() - started < timeout:
        if proc.poll() is not None:
            return None, f"exited {proc.returncode}"
        try:
            r = request(port, f"127.0.0.1:{port}", timeout=60)
            if r["status"]:
                return r["t_first"], r["status"]
        except OSError:
            pass
        time.sleep(0.01)
    return None, "timeout"


def kill_tree(proc):
    try:
        os.killpg(proc.pid, signal.SIGTERM)
        proc.wait(10)
    except (OSError, subprocess.TimeoutExpired):
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
        proc.wait()


def cli_run(binary, rec, cache, args, warm_requests=0):
    port = free_port()
    old = rec["PORT"]
    argv = [a.replace(old, str(port)) if old else a for a in rec["argv"]]
    home = EVID / "cli-home"
    home.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "WASMER_CACHE_DIR": str(cache), "WASMER_DIR": str(home)}
    prefix = ["taskset", "-c", args.edge_cpus] if args.edge_cpus else []
    log = open(EVID / "cli-last.log", "w")
    started = time.time()
    proc = subprocess.Popen([*prefix, binary, *argv], cwd=rec["cwd"], env=env, stdout=log, stderr=subprocess.STDOUT,
                            stdin=subprocess.DEVNULL, start_new_session=True)
    try:
        ready, status = poll_ready(port, proc, started, args.cli_timeout)
        row = {"ready_s": None if ready is None else round(ready - started, 4), "status": status}
        if ready and warm_requests:
            samples = []
            for i in range(args.warmup + warm_requests):
                r = request(port, f"127.0.0.1:{port}")
                if i >= args.warmup:
                    samples.append(round(r["ttfb"], 6))
            row["samples"] = samples
        try:
            row["rss_mb"] = round(int(next(l for l in open(f"/proc/{proc.pid}/status") if l.startswith("VmRSS:")).split()[1]) / 1024, 1)
        except (OSError, StopIteration):
            pass
        return row
    finally:
        kill_tree(proc)


def cmd_cli(args):
    lanes = {"v2": (args.v2, load_argv(args.argv)), "v1": (args.v1, load_argv(args.argv_v1))}
    done = done_keys(args.out)
    cases = select(sorted(lanes["v2"][1]), args.filter, args.representative)
    caches = EVID / "cli-cache"
    for lane in args.lanes.split(","):
        binary, recs = lanes[lane]
        for case in cases:
            if case not in recs:
                continue
            for rep in range(args.cold_n):
                if (case, f"{lane}-cold", rep) in done:
                    continue
                check_disk()
                cache = caches / f"{lane}-{slug(case)}-cold"
                shutil.rmtree(cache, ignore_errors=True)
                row = cli_run(binary, recs[case], cache, args)
                emit(args.out, {"case": case, "state": f"{lane}-cold", "rep": rep, "t": time.time(), **row,
                                "ttfb": row["ready_s"]})
                shutil.rmtree(cache, ignore_errors=True)
            cache = caches / f"{lane}-{slug(case)}-warm"
            want = [(case, f"{lane}-warm", r) for r in range(args.warm_n)] + [(case, f"{lane}-W", 0)]
            if all(k in done for k in want):
                continue
            check_disk()
            cli_run(binary, recs[case], cache, args)  # fill the cache
            for rep in range(args.warm_n):
                if (case, f"{lane}-warm", rep) in done:
                    continue
                last = rep == args.warm_n - 1
                row = cli_run(binary, recs[case], cache, args, warm_requests=args.nw if last else 0)
                samples = row.pop("samples", None)
                emit(args.out, {"case": case, "state": f"{lane}-warm", "rep": rep, "t": time.time(), **row,
                                "ttfb": row["ready_s"]})
                if samples:
                    emit(args.out, {"case": case, "state": f"{lane}-W", "rep": 0, "t": time.time(),
                                    "samples": samples, "ttfb": statistics.median(samples)})
            shutil.rmtree(cache, ignore_errors=True)


# ---------------------------------------------------------------- report

def stats(values):
    values = sorted(v for v in values if v is not None)
    if not values:
        return None
    q = lambda p: values[min(len(values) - 1, int(round(p * (len(values) - 1))))]
    return {"n": len(values), "median": statistics.median(values), "p90": q(0.9), "min": values[0],
            "iqr": q(0.75) - q(0.25)}


def fmt(value, scale=1000, digits=None):
    if value is None:
        return "–"
    if digits is None:
        digits = 1 if abs(value * scale) < 100 else 0
    return f"{value * scale:.{digits}f}"


def is_good(row):
    """A real response from the app: any status below 500, or warm samples without errors."""
    if row.get("ttfb") is None:
        return False
    status = row.get("status")
    if status is None:
        return bool(row.get("samples"))
    if isinstance(status, list):
        return bool(status) and 0 < max(status) < 500
    return isinstance(status, int) and 0 < status < 500


def cmd_report(args):
    rows = []
    for path in args.inputs:
        rows += [json.loads(line) for line in Path(path).read_text().splitlines() if line.strip()]
    by = {}
    for row in rows:
        by.setdefault((row["case"], row["state"]), []).append(row)
    cases = sorted({c for c, _ in by})
    lines = ["| case | state | n | median ms | p90 | min | p0 | p1 | p2 | p3 | p4 | p5 | compile ms | RSS MB | bad |",
             "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |"]
    order = ["C0", "C1", "C2", "W", "v2-cold", "v2-warm", "v2-W", "v1-cold", "v1-warm", "v1-W"]
    for case in cases:
        for st in order:
            group = by.get((case, st))
            if not group:
                continue
            vals = [v for r in group for v in (r.get("samples") or [r.get("ttfb")])]
            good = [r for r in group if is_good(r)]
            s = stats([v for r in good for v in (r.get("samples") or [r.get("ttfb")])])
            ph = {k: stats([r.get(k) for r in good if r.get("cold")]) for k in ("p0", "p1", "p2", "p3", "p4", "p5")}
            comp = stats([(r.get("compile_ms_p3") or 0) + (r.get("compile_ms_p4") or 0) for r in good if r.get("cold")])
            rss = max([r.get("rss_mb") or 0 for r in group] or [0])
            bad = len(group) - len(good)
            errs = sorted({str(r.get("status")) for r in group if r not in good} | {r["join_error"][:30] for r in group if r.get("join_error")})
            lines.append("| " + " | ".join([
                case, st, str(s["n"] if s else 0), fmt(s and s["median"]), fmt(s and s["p90"]), fmt(s and s["min"]),
                *[fmt(ph[k] and ph[k]["median"]) for k in ("p0", "p1", "p2", "p3", "p4", "p5")],
                "–" if not comp else f"{comp['median']:.0f}", f"{rss:.0f}" if rss else "–",
                f"{bad} {' '.join(errs)}" if bad or errs else ""]) + " |")
    # Compact comparison: median / p90 / min in ms per state.
    lines += ["", "| case | " + " | ".join(order) + " |", "| --- |" + " ---: |" * len(order)]
    for case in cases:
        cells = []
        for st in order:
            group = by.get((case, st)) or []
            good = [r for r in group if is_good(r)]
            s = stats([v for r in good for v in (r.get("samples") or [r.get("ttfb")])])
            cells.append("–" if not s else f"{fmt(s['median'])} / {fmt(s['p90'])} / {fmt(s['min'])}")
        lines.append(f"| {case} | " + " | ".join(cells) + " |")
    text = "\n".join(lines) + "\n"
    if args.output:
        Path(args.output).write_text(text)
    print(text)


# ---------------------------------------------------------------- main

def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--state", default=os.environ.get("EDGE_STATE", str(N / "edge-state-cs")))
    common.add_argument("--argv", default=str(EVID / "argv/argv.jsonl"))
    common.add_argument("--filter", action="append", default=[])
    common.add_argument("--representative", action="store_true")
    common.add_argument("--edge-cpus", default=os.environ.get("EDGE_CPUS", "0-3"))
    common.add_argument("--warmup", type=int, default=20)
    common.add_argument("--nw", type=int, default=200)
    p = sub.add_parser("capture", parents=[common])
    p.add_argument("--v2", default=str(N / "bin/wasmer-v2"))
    p.add_argument("--registry-dir", default=str(N / "cache/js/registry"))
    p = sub.add_parser("routers", parents=[common])
    p = sub.add_parser("edge", parents=[common])
    p.add_argument("--out", required=True)
    p.add_argument("--edge-bin", default=os.environ.get("EDGE_BIN", str(N / "dev/edge-local/target/release/edge")))
    p.add_argument("--port-base", type=int, default=int(os.environ.get("EDGE_PORT_BASE", "10000")))
    p.add_argument("--memory-max", default=os.environ.get("EDGE_MEMORY_MAX", "3G"))
    p.add_argument("--idle-ttl", type=int, default=2, help="reuse_last_instance_ttl_secs (scale to zero)")
    p.add_argument("--states", default="C0,C1,C2,W")
    p.add_argument("--n0", type=int, default=5)
    p.add_argument("--n1", type=int, default=10)
    p.add_argument("--n2", type=int, default=20)
    p = sub.add_parser("cli", parents=[common])
    p.add_argument("--out", required=True)
    p.add_argument("--lanes", default="v2,v1")
    p.add_argument("--v2", default=str(N / "bin/wasmer-v2"))
    p.add_argument("--v1", default=os.environ.get("WASMER_V1", str(N / "tools/wasmer-v1/bin/wasmer")))
    p.add_argument("--argv-v1", default=str(EVID / "argv/argv-v1.jsonl"))
    p.add_argument("--cold-n", type=int, default=5)
    p.add_argument("--warm-n", type=int, default=10)
    p.add_argument("--cli-timeout", type=int, default=300)
    p = sub.add_parser("report")
    p.add_argument("inputs", nargs="+")
    p.add_argument("--output")
    args = parser.parse_args()
    {"capture": cmd_capture, "routers": cmd_routers, "edge": cmd_edge, "cli": cmd_cli, "report": cmd_report}[args.cmd](args)


if __name__ == "__main__":
    main()
