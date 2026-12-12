"""Shared helpers for the Stage 4 long-run drivers (edge/longrun/*.py).

Written by an AI agent (Claude) for the wasmopticon edge lane.

The drivers talk to a dedicated Edge node (EDGE_PORT_BASE, default 11000,
state in $N/edge-state-lr) that edge/node.sh starts. Routers are named
lr-<app>; their env matches what the fixture's `wasmer run` passes, so the
v2 CLI baseline and Edge serve the same guest configuration.
"""

import http.client
import json
import os
import shutil
import signal
import socket
import subprocess
import threading
import time
from pathlib import Path

N = Path(os.environ.get("N", "/var/lib/semantic.home-semantic/node"))
SUITE = N / "dev/wasmopticon"
HERE = Path(__file__).resolve().parent
# Measurements use the baseline jemalloc build, pinned to a private copy so Fix-N builds
# into the shared target cannot swap the binary between node restarts.
EDGE_SHA = "6c1b3958e40d750048f3368c4749b39dc6c6303b3856024535e50964ce77d789"
EDGE_BIN = os.environ.get("EDGE_BIN", str(N / "dev/edge-local/edge-baseline-6c1b3958"))


def edge_bin_ok():
    import hashlib
    try:
        with open(EDGE_BIN, "rb") as handle:
            return hashlib.file_digest(handle, "sha256").hexdigest() == EDGE_SHA
    except OSError:
        return False
WASMER_V2 = os.environ.get("WASMER_V2", str(N / "bin/wasmer-v2"))
BASE = int(os.environ.get("EDGE_PORT_BASE", "11000"))
STATE = Path(os.environ.get("EDGE_STATE", N / "edge-state-lr"))
EVIDENCE = Path(os.environ.get("LR_EVIDENCE", N / "evidence/edge-suite/longrun"))
NODE_LOGS = EVIDENCE / "node"
HTTP_PORT = BASE + 80
JS_REGISTRY = Path(os.environ.get("REGISTRY_DIR", N / "cache/js/registry"))
PY_REGISTRY = SUITE / "python/wasix-suite-support/.anybuild/registry"
ARTILLERY = SUITE / "perf/node_modules/.bin/artillery"
NODE_PATH_DIR = N / "tools/node/bin"
MIN_FREE_GB = 10
API_ENV = {"EDGE_NODEAPI_ENDPOINT": f"http://127.0.0.1:{BASE + 51}", "EDGE_NODEAPI_TOKEN": "local-insecure",
           "EDGE_NODEAPI_SERVER": "127.0.0.1"}
PYENV = {"PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": "/app:/opt/venv/lib/python3.13/site-packages"}
VOLUME_ID = "0193a6f0-1c2d-7e3f-8a4b-5c6d7e8f9a0b"  # shared volume for fastapi-sqlalchemy state (apps may set volume_id)


def pkg(case):
    index = json.loads((STATE / "index.json").read_text())
    return index["cases"][case]["package_id"], index["cases"][case]["package"]


# Each app: suite case, guest port, env, command/args, readiness path and
# expected status, Artillery scenario, and extra `wasmer run` flags for v2.
APPS = {
    "sws": dict(case="static/static-web-server", port=8080, env={"SERVER_HOST": "0.0.0.0", "SERVER_PORT": "8080"},
                ready="/", yml="static-web-server.yml", v2_extra=[]),
    "fastify": dict(case="javascript/fastify-edgejs", port=8080, env={"HOST": "0.0.0.0", "PORT": "8080"},
                    command="start", ready="/", yml="fastify-edgejs.yml",
                    v2_extra=["--include-webc", str(JS_REGISTRY), "--entrypoint", "start"]),
    "django": dict(case="python/django-starter-suite", port=8080, env={"HOST": "0.0.0.0", "PORT": "8080", **PYENV},
                   # suite_settings.ALLOWED_HOSTS is hardcoded to ["127.0.0.1"] (no env), so
                   # Django answers 400 on Edge Hosts; it is excluded from the Edge long runs.
                   ready="/admin/login/", yml="django-starter.yml", v2_extra=["--include-webc", str(PY_REGISTRY)]),
    "laravel": dict(case="php/laravel-starter-suite", port=8080,
                    env={"PHP_INI_SCAN_DIR": "/opt/assets", "PHPIX_PHP_THREADS": "1", "APP_ENV": "production",
                         "APP_DEBUG": "false", "APP_KEY": "base64:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=",
                         "APP_URL": "http://127.0.0.1", "LOG_CHANNEL": "stderr", "SESSION_DRIVER": "cookie",
                         "CACHE_STORE": "file", "QUEUE_CONNECTION": "sync", "DB_CONNECTION": "sqlite",
                         "DB_DATABASE": "/suite-db/starter.sqlite"},
                    volume="/suite-db", volume_id="0193a6f0-1c2d-7e3f-8a4b-5c6d7e8f9a0c",
                    command="local", args=["-S", "0.0.0.0:8080", "-t", "/app/public"], ready="/", yml="laravel-starter.yml",
                    v2_extra=["--include-webc", str(SUITE / "php/laravel-starter-suite/.anybuild/suite/registry"),
                              "--entrypoint", "local"]),
    "fastapi-sql": dict(case="python/fastapi-sqlalchemy-suite", port=8080,
                        env={"HOST": "0.0.0.0", "PORT": "8080", **PYENV, "SQLITE_PATH": "/suite-db/todos.db"},
                        volume="/suite-db", ready="/", yml="fastapi-sqlalchemy.yml",
                        v2_extra=["--include-webc", str(PY_REGISTRY)]),
    "sse": dict(case="python/fastapi-sse-suite", port=8080, env={"HOST": "0.0.0.0", "PORT": "8080", **PYENV},
                ready="/", v2_extra=["--include-webc", str(PY_REGISTRY)]),
    "largebody": dict(case="python/fastapi-large-body-suite", port=8080, env={"HOST": "0.0.0.0", "PORT": "8080", **PYENV},
                      ready="/", v2_extra=["--include-webc", str(PY_REGISTRY)]),
}


def domain(app):
    return f"lr-{app}.edge.localhost"


def log(*parts):
    print(time.strftime("%H:%M:%S"), *parts, flush=True)


# ---------------------------------------------------------------- host state
def free_gb():
    return shutil.disk_usage("/").free / 2**30


def check_disk():
    gb = free_gb()
    if gb < MIN_FREE_GB:
        raise SystemExit(f"stopping: {gb:.1f} GB free on / (< {MIN_FREE_GB})")
    return gb


def du_mb(path):
    total = 0
    for root, _, files in os.walk(path):
        for name in files:
            try:
                total += os.lstat(os.path.join(root, name)).st_size
            except OSError:
                pass
    return round(total / 1e6, 1)


def node_pid():
    """Edge pid: node.pid, else the MainPID of node.sh's wasmopticon-edge-<base> service."""
    for source in ("file", "unit"):
        try:
            if source == "file":
                pid = int((STATE / "node.pid").read_text())
            else:
                out = subprocess.run(["systemctl", "show", "-p", "MainPID", "--value", f"wasmopticon-edge-{BASE}"],
                                     capture_output=True, text=True).stdout.strip()
                pid = int(out)
            if pid > 0:
                os.kill(pid, 0)
                return pid
        except (OSError, ValueError):
            continue
    return None


def proc_stats(pid):
    out = {"pid": pid}
    try:
        status = Path(f"/proc/{pid}/status").read_text()
        for line in status.splitlines():
            key, _, value = line.partition(":")
            if key in ("VmRSS", "VmHWM"):
                out[key.lower() + "_mb"] = int(value.split()[0]) // 1024
            elif key == "Threads":
                out["threads"] = int(value)
        out["fds"] = len(os.listdir(f"/proc/{pid}/fd"))
    except OSError:
        out["dead"] = True
    return out


def sample():
    pid = node_pid()
    row = {"t": round(time.time(), 1), "free_gb": round(free_gb(), 2),
           "compiler_cache_mb": du_mb(STATE / "data/compiler_cache")}
    if pid:
        row.update(proc_stats(pid))
        row.update(cgroup_mem())
    else:
        row["dead"] = True
    try:
        row["instances"] = len(instances())
    except Exception as error:  # noqa: BLE001 - recorded, not fatal
        row["instances_error"] = str(error)[:200]
    try:
        mem = dict(line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines())
        row["host_avail_mb"] = int(mem["MemAvailable"].split()[0]) // 1024
    except (OSError, KeyError):
        pass
    return row


class Sampler(threading.Thread):
    """Append sample() rows every `interval` s; stop at < MIN_FREE_GB free."""

    def __init__(self, path, interval=60, extra=None):
        super().__init__(daemon=True)
        self.path, self.interval, self.extra = Path(path), interval, extra
        self.stop_event = threading.Event()
        self.disk_low = False

    def run(self):
        with self.path.open("a") as out:
            while True:
                row = sample()
                if self.extra:
                    row.update(self.extra())
                out.write(json.dumps(row) + "\n")
                out.flush()
                if row["free_gb"] < MIN_FREE_GB:
                    self.disk_low = True
                if self.stop_event.wait(self.interval):
                    return

    def stop(self):
        self.stop_event.set()
        self.join(10)


# ---------------------------------------------------------------- edge node
def edge_api(*args, timeout=60):
    return subprocess.run([EDGE_BIN, "api", *args], env={**os.environ, **API_ENV}, capture_output=True, text=True,
                          timeout=timeout)


def instances(app=None):
    out = edge_api("workload", "instance-list", "--json", timeout=30)
    if out.returncode != 0:
        raise RuntimeError(out.stderr[-300:])
    rows = json.loads(out.stdout or "[]")
    if isinstance(rows, dict):
        rows = rows.get("instances") or rows.get("items") or []
    if app:
        pkg_id = pkg(APPS[app]["case"])[0]
        name = pkg_id.split("@")[0]
        rows = [r for r in rows if name in json.dumps(r)]
    return rows


def router_entity(app):
    spec = APPS[app]
    package_id, _ = pkg(spec["case"])
    caps = {"web_gateway": {"expose_detailed_errors": True},
            "wasi": {"env_vars": [{"name": k, "value": v} for k, v in spec["env"].items()]}}
    if spec.get("args"):
        caps["wasi"]["cli_args"] = spec["args"]
    if spec.get("volume"):
        caps["fs"] = {"volumes": [{"name": "lr-data", "source": {"shared": {"id": spec.get("volume_id", VOLUME_ID)}},
                                   "mounts": [{"mount_path": spec["volume"]}]}]}
    handler = {"source": package_id, "capabilities": caps}
    if spec.get("command"):
        handler["command"] = spec["command"]
    return {"kind": "wasmer.io/HttpRouter.v1alpha1", "meta": {"name": f"lr-{app}"},
            "spec": {"domains": [domain(app)], "routes": [{"handler": {"spawn": handler}}]}}


def upsert(app):
    path = STATE / f"lr-{app}.router.json"
    path.write_text(json.dumps(router_entity(app), indent=2))
    out = edge_api("confdb", "entity-upsert", str(path))
    if out.returncode != 0:
        raise RuntimeError(f"upsert lr-{app}: {out.stderr[-500:]}")


def fix_pid_file():
    pid = node_pid()
    if pid:
        (STATE / "node.pid").write_text(f"{pid}\n")


def node_sh(action, variant=None, extra_env=None, cpus="0-3", memory_max=None):
    """Run edge/node.sh (or a longrun/<variant>/node.sh symlink, which picks up that
    directory's platform.yaml.in). node.sh runs Edge as its own systemd service
    (wasmopticon-edge-<base>) with MemoryMax and CPUAffinity, so it outlives us."""
    script = HERE / variant / "node.sh" if variant else SUITE / "edge/node.sh"
    env = {**os.environ, "EDGE_BIN": EDGE_BIN, "EDGE_PORT_BASE": str(BASE), "EDGE_STATE": str(STATE),
           "EDGE_LOGS": str(NODE_LOGS), "EDGE_CPUS": cpus, "N": str(N),
           "EDGE_MEMORY_MAX": memory_max or os.environ.get("LR_NODE_MEMORY_MAX", "4G"), **(extra_env or {})}
    started = time.time()
    fix_pid_file()
    with (EVIDENCE / "node-sh.log").open("a") as out:
        rc = subprocess.run([str(script), action], env=env, stdin=subprocess.DEVNULL, stdout=out,
                            stderr=subprocess.STDOUT).returncode
    if action in ("start", "restart"):
        # node.sh's pid file can hold a literal "$" (systemd expands $$); judge by the unit and the port.
        for _ in range(600):
            fix_pid_file()
            if node_pid() and request("sws", "/", timeout=2, host="lr-none.invalid")["status"] in (400, 404, 200):
                rc = 0
                break
            time.sleep(0.2)
    log(f"node.sh {action}{' (' + variant + ')' if variant else ''}: rc={rc} in {time.time() - started:.1f}s")
    return rc


def node_log():
    return Path(os.path.realpath(STATE / "node.log"))


def log_scan(path, offset=0, patterns=("panicked", " ERROR ", "corrupt", "SIGSEGV", "deadlock")):
    import re
    ansi = re.compile(r"\x1b\[[0-9;]*m")
    hits = []
    try:
        with open(path, errors="replace") as handle:
            handle.seek(offset)
            for line in handle:
                line = ansi.sub("", line)
                if any(p in line for p in patterns):
                    hits.append(line.rstrip()[:500])
    except OSError:
        pass
    return hits


# ---------------------------------------------------------------- requests
def request(app, path="/", method="GET", body=None, headers=None, timeout=60, port=None, host=None, read=True):
    """One HTTP request. Direct to Edge with Host unless `port` is given (hostproxy or v2)."""
    started = time.monotonic()
    hdrs = {"Host": host or (domain(app) if port is None else "127.0.0.1"), **(headers or {})}
    conn = http.client.HTTPConnection("127.0.0.1", port or HTTP_PORT, timeout=timeout)
    try:
        conn.request(method, path, body=body, headers=hdrs)
        resp = conn.getresponse()
        ttfb = time.monotonic() - started
        data = resp.read() if read else b""
        return {"status": resp.status, "ttfb": round(ttfb, 4), "total": round(time.monotonic() - started, 4),
                "bytes": len(data), "instance": resp.getheader("x-edge-instance-id"),
                "request_id": resp.getheader("x-wasmer-request-id"), "outcome": resp.getheader("x-edge-request-outcome"),
                "body": data}
    except Exception as error:  # noqa: BLE001
        return {"status": 0, "error": f"{type(error).__name__}: {error}"[:300], "total": round(time.monotonic() - started, 4)}
    finally:
        conn.close()


def purge(app):
    return request(app, "/", headers={"x-edge-purge-instances": "1"}, timeout=30)


def wait_ready(app, timeout=180, port=None):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        last = request(app, APPS[app]["ready"], port=port, timeout=60)
        if last["status"] == 200:
            return last
        time.sleep(0.5)
    raise RuntimeError(f"{app} not ready: {last}")


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


# ---------------------------------------------------------------- servers
class Proc:
    def __init__(self, argv, logfile, env=None, cwd=None):
        self.logfile = open(logfile, "ab")
        self.proc = subprocess.Popen(argv, stdout=self.logfile, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                     env={**os.environ, **(env or {})}, cwd=cwd, start_new_session=True)

    def stop(self):
        if self.proc.poll() is None:
            os.killpg(self.proc.pid, signal.SIGTERM)
            try:
                self.proc.wait(15)
            except subprocess.TimeoutExpired:
                os.killpg(self.proc.pid, signal.SIGKILL)
                self.proc.wait()
        self.logfile.close()


def start_hostproxy(app, logdir):
    port = free_port()
    proc = Proc(["python3", str(SUITE / "edge/hostproxy.py"), "--listen", f"127.0.0.1:{port}", "--host", domain(app),
                 "--upstream", f"127.0.0.1:{HTTP_PORT}"], Path(logdir) / f"hostproxy-{app}.log")
    time.sleep(0.5)
    return port, proc


def start_v2(app, logdir, cpus=None):
    spec = APPS[app]
    port = free_port()
    _, package = pkg(spec["case"])
    wasmer_dir = Path(logdir) / f"v2-{app}-wasmer"
    wasmer_dir.mkdir(parents=True, exist_ok=True)
    env_args = []
    env = dict(spec["env"])
    if app == "sws":
        env["SERVER_PORT"] = str(port)  # sws listens on SERVER_PORT; publish maps the same port
    for key, value in env.items():
        env_args += ["--env", f"{key}={value}"]
    guest_port = port if app == "sws" else spec["port"]
    extra = list(spec["v2_extra"])
    if spec.get("volume"):
        vol = Path(logdir) / f"v2-{app}-volume"
        vol.mkdir(parents=True, exist_ok=True)
        extra += ["--volume", f"{vol}:{spec['volume']}"]
    argv = [WASMER_V2, "run", "--cranelift", "--offline", "--publish", f"127.0.0.1:{port}:{guest_port}", *extra,
            *env_args, package]
    if spec.get("args"):
        argv += ["--", *spec["args"]]
    if cpus:
        argv = ["taskset", "-c", cpus, *argv]
    # Reuse one cache dir per app across runs so v2 is "warm cache" like Edge's compiler_cache.
    cache = N / "cache/longrun-v2" / app
    cache.mkdir(parents=True, exist_ok=True)
    proc = Proc(argv, Path(logdir) / f"v2-{app}.log", env={"WASMER_DIR": str(wasmer_dir), "WASMER_CACHE_DIR": str(cache)})
    wait_ready(app, port=port, timeout=240)
    return port, proc


# ---------------------------------------------------------------- artillery
def artillery(app, target_port, out_json, rate, duration, host=None, max_vusers=None, cpus=None):
    """Run the app's perf scenario at `rate` arrivals/s for `duration` s; return a summary."""
    spec = APPS[app]
    headers = {"Accept-Encoding": "identity"}
    if host:
        headers["Host"] = host
    overrides = {"config": {"phases": [{"duration": duration, "arrivalRate": rate,
                                        "maxVusers": max_vusers or max(20, int(rate * 10))}],
                            "http": {"defaults": {"headers": headers}}}}
    argv = [str(ARTILLERY), "run", "--platform", "local", "--target", f"http://127.0.0.1:{target_port}",
            "--overrides", json.dumps(overrides), "--output", str(out_json), str(SUITE / "perf" / spec["yml"])]
    if cpus:
        argv = ["taskset", "-c", cpus, *argv]
    env = {"ARTILLERY_DISABLE_TELEMETRY": "1", "PATH": f"{NODE_PATH_DIR}:{os.environ['PATH']}"}
    with open(str(out_json) + ".log", "w") as logf:
        rc = subprocess.run(argv, env={**os.environ, **env}, stdout=logf, stderr=subprocess.STDOUT,
                            timeout=duration + 300).returncode
    return summarize(out_json, rc)


def summarize(out_json, rc=None):
    try:
        agg = json.loads(Path(out_json).read_text())["aggregate"]
    except (OSError, KeyError, ValueError):
        return {"rc": rc, "error": "no report"}
    counters, summaries = agg.get("counters", {}), agg.get("summaries", {})
    rt = summaries.get("http.response_time", {})
    codes = {k.split(".")[-1]: v for k, v in counters.items() if k.startswith("http.codes.")}
    errors = {k[len("errors."):]: v for k, v in counters.items() if k.startswith("errors.")}
    requests = counters.get("http.requests", 0)
    # The scenarios' expect plugin (reportFailuresAsErrors) turns failed assertions into errors.* and
    # vusers.failed; some scenarios expect a 404, so status codes alone do not mean failure.
    bad = sum(errors.values())
    return {"rc": rc, "requests": requests, "codes": codes, "errors": errors,
            "vusers_failed": counters.get("vusers.failed", 0), "vusers_completed": counters.get("vusers.completed", 0),
            "http_5xx": sum(v for k, v in codes.items() if k.startswith("5")), "p50": rt.get("median"), "p95": rt.get("p95"), "p99": rt.get("p99"), "max": rt.get("max"),
            "rps": agg.get("rates", {}).get("http.request_rate"), "error_rate": round(bad / requests, 5) if requests else None}


# ---------------------------------------------------------------- locking
class host_lock:
    """flock -x on $LOCK for one batch (callers keep each batch under 45 min)."""

    def __init__(self, purpose, shared=False):
        import fcntl
        self.fcntl, self.purpose, self.shared = fcntl, purpose, shared
        self.path = os.environ.get("LOCK", f"/tmp/wasix-expansion-perf-{os.getuid()}.lock")

    def __enter__(self):
        # Same protocol as $N/bin/hostlock: exclusive takers hold $LOCK.gate while waiting for and
        # holding $LOCK (writer preference); shared takers pass through the gate first.
        self.gate = open(self.path + ".gate", "a")
        self.handle = open(self.path, "a")
        started = time.time()
        log(f"waiting for {'shared' if self.shared else 'exclusive'} host lock ({self.purpose})")
        self.fcntl.flock(self.gate, self.fcntl.LOCK_EX)
        if self.shared:
            self.fcntl.flock(self.gate, self.fcntl.LOCK_UN)
        self.fcntl.flock(self.handle, self.fcntl.LOCK_SH if self.shared else self.fcntl.LOCK_EX)
        self.acquired = time.time()
        log(f"host lock acquired after {self.acquired - started:.0f}s")
        return self

    def __exit__(self, *exc):
        self.fcntl.flock(self.handle, self.fcntl.LOCK_UN)
        self.handle.close()
        self.fcntl.flock(self.gate, self.fcntl.LOCK_UN)
        self.gate.close()
        log(f"host lock released after {time.time() - self.acquired:.0f}s held ({self.purpose})")


class Traffic(threading.Thread):
    """Closed-loop requests to one app (direct Host) every `interval` s; results kept in memory."""

    def __init__(self, app, path=None, interval=0.2, timeout=30, check=None, **kwargs):
        super().__init__(daemon=True)
        self.app, self.path, self.interval, self.timeout = app, path or APPS[app]["ready"], interval, timeout
        self.check, self.kwargs = check, kwargs
        self.results, self.stop_event = [], threading.Event()

    def run(self):
        while not self.stop_event.is_set():
            t = time.time()
            r = request(self.app, self.path, timeout=self.timeout, **self.kwargs)
            body = r.pop("body", b"")
            if self.check and r["status"] == 200:
                r["content_ok"] = self.check(body)
            r["t"] = round(t, 3)
            self.results.append(r)
            self.stop_event.wait(max(0.0, self.interval - (time.time() - t)))

    def stop(self):
        self.stop_event.set()
        self.join(self.timeout + 5)
        return self.results


def sse_check(body):
    return body.count(b"event: progress") == 2 and b"data: end" in body


def cgroup_mem():
    """memory.stat anon/file and memory.events max/oom of the node's scope, in MB."""
    pid = node_pid()
    if not pid:
        return {}
    try:
        cg = Path("/sys/fs/cgroup") / Path(f"/proc/{pid}/cgroup").read_text().strip().split(":", 2)[2].lstrip("/")
        stat = dict(line.split() for line in (cg / "memory.stat").read_text().splitlines())
        events = dict(line.split() for line in (cg / "memory.events").read_text().splitlines())
        return {"anon_mb": int(stat["anon"]) >> 20, "file_mb": int(stat["file"]) >> 20,
                "current_mb": int((cg / "memory.current").read_text()) >> 20, "max_events": int(events["max"]),
                "oom_kill": int(events["oom_kill"])}
    except (OSError, KeyError, ValueError, IndexError):
        return {}
