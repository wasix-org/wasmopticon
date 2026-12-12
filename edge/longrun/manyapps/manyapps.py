#!/usr/bin/env python3
"""B17 copy of WS-R2 manyapps.py (AI agent, Claude): --parallel-warm warms all light apps at once.
WS-R2 (AI agent, Claude): many-app Edge soak on one node (capacity ramp, then a 1-hour soak).

Apps: the 104 Edge routers round 1's stage 2 (b) generated (quickjs and :external rows, DB rows),
rewritten to this host's shared DB containers (mariadb 18301, postgres 18302, redis 18303) and an
HTTP upstream (18304). The heavy apps are lrlib's lr-sws/lr-fastify/lr-laravel/lr-fastapi-sql
(Artillery, fresh volume), lr-sse (SSE loop) and the astro :external router (paced loader).
Every other app gets a light paced loader (--light-rate req/s) on its health route, with a check
that the status matches the status first seen and that the body is non-empty.

  ramp: add light apps in batches; after each batch settle and sample; stop at OOM, node death,
        cgroup memory.current >= 92% of the cap, host MemAvailable < 4.5 GB, or >1% errors.
  soak: upsert heavy + the first --count light apps of the ramp order; 5-min segments with
        s2z / purge / restart events at the given segment ends.
"""

import argparse
import subprocess
import os
import json
import math
import re
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import lrlib as L  # noqa: E402

# The stage-2 output directory (wasix-suite.py --edge --output) whose edge-router.json files list the apps.
STAGE2 = Path(os.environ.get("MANYAPPS_STAGE2", "stage2"))
HEAVY_ART = {"sws": 48, "fastify": 48, "laravel": 6, "fastapi-sql": 6}
# stage-2 routers whose fixture is already loaded heavy through an lr-* router
HEAVY_DUP = {"static-static-web-server-edge-1", "javascript-fastify-edgejs-edge-1", "php-laravel-starter-suite-edge-1",
             "python-fastapi-sqlalchemy-suite-edge-1", "python-fastapi-sse-suite-edge-1"}
ESM = "javascript-astro-ssr-edgejs-external-edge-1"
ALT_ROUTES = ["/health", "/healthz", "/api/health", "/ping", "/status"]
STATE = {"phase": "setup", "segment": -1, "apps": 0}


def jlog(path, row):
    with Path(path).open("a") as handle:
        handle.write(json.dumps(row) + "\n")


# ---------------------------------------------------------------- routers
def rewrite(entity):
    spawn = entity["spec"]["routes"][0]["handler"]["spawn"]
    env = {v["name"]: v["value"] for v in spawn["capabilities"].get("wasi", {}).get("env_vars", [])}
    name = entity["meta"]["name"]
    if "DB_PORT" in env:
        if env.get("DB_USERNAME") == "postgres":
            env["DB_PORT"] = "18302"
            if "postgresql-edgejs" in name:
                env["DB_NAME"] = "todos_pg"
        elif "redis" in name:
            env["DB_PORT"] = "18303"
        else:
            env["DB_PORT"] = "18301"
    if "REDIS_PORT" in env:
        env["REDIS_PORT"] = "18303"
    if "UPSTREAM_ORIGIN" in env:
        env["UPSTREAM_ORIGIN"] = "http://10.0.2.2:18304"
    if "UPSTREAM_PORT" in env:
        env["UPSTREAM_PORT"] = "18304"
    if "wasi" in spawn["capabilities"]:
        spawn["capabilities"]["wasi"]["env_vars"] = [{"name": k, "value": v} for k, v in env.items()]
    return entity


def stage2_routers():
    out = {}
    for path in sorted(STAGE2.glob("*/logs/**/edge-router.json")):
        entity = rewrite(json.loads(path.read_text()))
        out[entity["meta"]["name"]] = entity
    return out


def category(name):
    if name.endswith("-external-edge-1") or "-external-" in name:
        return "external"
    return name.split("-", 1)[0]


def ramp_order(routers):
    """Interleave categories so any prefix is a mix of static/php/python/quickjs/external."""
    cats = {}
    for name in routers:
        if name in HEAVY_DUP or name == ESM:
            continue
        cats.setdefault(category(name), []).append(name)
    order = []
    while any(cats.values()):
        for cat in sorted(cats):
            if cats[cat]:
                order.append(cats[cat].pop(0))
    return order


def upsert_entity(entity):
    path = L.STATE / "many" / f"{entity['meta']['name']}.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(entity, indent=2))
    out = L.edge_api("confdb", "entity-upsert", str(path))
    if out.returncode != 0:
        raise RuntimeError(f"upsert {entity['meta']['name']}: {out.stderr[-300:]}")


def delete_router(name):
    return L.edge_api("confdb", "entity-delete", f"wasmer.io/HttpRouter.v1alpha1:{name}").returncode


# ---------------------------------------------------------------- load
class Loader:
    """`workers` threads, each paced to rate/workers req/s; pausable. Results: (t, ok, status, total_s, err)."""

    def __init__(self, name, host, path, rate, workers=1, expect=200, check=None, timeout=30):
        self.name, self.host, self.path, self.expect, self.check, self.timeout = name, host, path, expect, check, timeout
        self.rate, self.workers, self.interval = rate, workers, workers / rate
        self.results = []
        self.paused, self.stopped = threading.Event(), threading.Event()
        self.busy = [False] * workers
        self.threads = [threading.Thread(target=self.run, args=(i,), daemon=True) for i in range(workers)]
        for th in self.threads:
            th.start()

    def run(self, i):
        time.sleep((i + (hash(self.name) % 97) / 97) * self.interval / self.workers)
        while not self.stopped.is_set():
            if self.paused.is_set():
                time.sleep(0.2)
                continue
            t = time.time()
            self.busy[i] = True
            r = L.request("x", self.path, timeout=self.timeout, host=self.host)
            self.busy[i] = False
            body = r.pop("body", b"")
            ok = r["status"] == self.expect and (bool(body) or 300 <= self.expect < 400 or self.expect == 204)
            if ok and self.check:
                ok = self.check(body)
            err = "" if ok else (r.get("error") or f"status {r['status']} bytes {len(body)} {body[:80]!r}")[:160]
            self.results.append((round(t, 3), ok, r["status"], r.get("total"), err))
            self.stopped.wait(max(0.0, self.interval - (time.time() - t)))

    def pause(self):
        self.paused.set()

    def wait_idle(self):
        deadline = time.time() + self.timeout + 5
        while any(self.busy) and time.time() < deadline:
            time.sleep(0.1)

    def resume(self):
        self.paused.clear()

    def stop(self):
        self.stopped.set()

    def window(self, t0, t1):
        rows = [r for r in self.results if t0 <= r[0] < t1]
        lat = sorted(r[3] for r in rows if r[3] is not None and r[1])
        p95 = round(lat[min(len(lat) - 1, math.ceil(0.95 * len(lat)) - 1)] * 1000, 1) if lat else None
        bad = [r for r in rows if not r[1]]
        return {"requests": len(rows), "errors": len(bad), "p95": p95,
                "p50": round(lat[len(lat) // 2] * 1000, 1) if lat else None,
                "error_samples": [list(r) for r in bad[:3]]}


def first_status(host, path, timeout=180):
    r = L.request("x", path, timeout=timeout, host=host)
    return r["status"], r.get("total"), len(r.get("body") or b""), (r.get("error") or "")[:200]


def choose_route(name, host):
    st, total, nbytes, err = first_status(host, "/")
    tried = [("/", st, total, err)]
    if 0 < st < 500 and (nbytes or 300 <= st < 400):
        return "/", st, tried
    for path in ALT_ROUTES:
        s2, t2, n2, e2 = first_status(host, path, timeout=60)
        tried.append((path, s2, t2, e2))
        if 200 <= s2 < 300 and n2:
            return path, s2, tried
    return None, st, tried


def probe(host, path, levels=(1, 2, 4, 8), seconds=15):
    rows = []
    for conc in levels:
        res, stop = [], time.time() + seconds

        def worker():
            while time.time() < stop:
                r = L.request("x", path, timeout=30, host=host)
                res.append((r["status"] == 200, r.get("total") or 30))

        ths = [threading.Thread(target=worker) for _ in range(conc)]
        t0 = time.time()
        for th in ths:
            th.start()
        for th in ths:
            th.join()
        lat = sorted(x[1] for x in res)
        rows.append({"conc": conc, "n": len(res), "errors": sum(1 for x in res if not x[0]),
                     "rps": round(len(res) / (time.time() - t0), 2),
                     "p95_ms": round(lat[min(len(lat) - 1, int(0.95 * len(lat)))] * 1000, 1) if lat else None})
        L.log("probe", host, rows[-1])
    good = [r for r in rows if r["errors"] == 0 and r["p95_ms"] is not None and r["p95_ms"] <= 2000]
    return {"levels": rows, "knee_rps": max((r["rps"] for r in good), default=1.0)}


def wait_empty(timeout=900):
    t0, last = time.time(), None
    while time.time() - t0 < timeout:
        try:
            rows = L.instances()
            last = len(rows)
        except Exception as error:  # noqa: BLE001
            last, rows = f"err {error}"[:100], []
        if last == 0:
            return round(time.time() - t0, 1), 0, []
        time.sleep(5)
    return round(time.time() - t0, 1), last, [json.dumps(r)[:300] for r in rows[:10]]


# ---------------------------------------------------------------- setup
def start_node(cap, cpus, events):
    rc = L.node_sh("start", memory_max=cap, cpus=cpus)
    jlog(events, {"t": time.time(), "event": "node_start", "rc": rc, "cap": cap})
    return rc


def setup_heavy(routers, out, events, esm_rate=None):
    for app in list(HEAVY_ART) + ["sse"]:
        L.upsert(app)
    upsert_entity(routers[ESM])
    ready = {}
    for app in list(HEAVY_ART) + ["sse"]:
        t0 = time.time()
        r = L.wait_ready(app, timeout=300)
        ready[app] = round(time.time() - t0, 1)
    esm_host = routers[ESM]["spec"]["domains"][0]
    st, total, _, err = first_status(esm_host, "/")
    ready[ESM] = (st, total, err)
    jlog(events, {"t": time.time(), "event": "heavy_ready", "ready": ready})
    if esm_rate is None:
        p = probe(esm_host, "/")
        esm_rate = max(0.5, round(0.3 * p["knee_rps"], 1))
        (out / "esm-probe.json").write_text(json.dumps({**p, "rate": esm_rate}, indent=2))
    return esm_host, esm_rate


def heavy_loaders(esm_host, esm_rate, with_art_loaders):
    loaders = {"sse": Loader("sse", L.domain("sse"), "/events", 1.0, expect=200, check=L.sse_check),
               "esm-astro": Loader("esm-astro", esm_host, "/", esm_rate, workers=max(2, min(8, math.ceil(esm_rate))))}
    if with_art_loaders:  # ramp: paced loaders stand in for Artillery
        for app, rate in HEAVY_ART.items():
            loaders["lr-" + app] = Loader("lr-" + app, L.domain(app), L.APPS[app]["ready"], rate,
                                          workers=max(2, min(16, math.ceil(rate / 4))))
    return loaders


def add_light(name, entity, rate, routes, loaders, events):
    upsert_entity(entity)
    host = entity["spec"]["domains"][0]
    t0 = time.time()
    path, st, tried = choose_route(name, host)
    row = {"t": t0, "event": "add", "app": name, "route": path, "status": st, "ready_s": round(time.time() - t0, 1),
           "tried": tried}
    jlog(events, row)
    if path is None:
        delete_router(name)
        return False
    routes[name] = {"path": path, "expect": st, "host": host}
    loaders[name] = Loader(name, host, path, rate, expect=st)
    return True


def node_row():
    row = L.sample()
    row.update({k: STATE[k] for k in ("phase", "segment", "apps")})
    return row


# ---------------------------------------------------------------- modes
def do_ramp(args, routers, out, events):
    order = ramp_order(routers)
    (out / "ramp-order.json").write_text(json.dumps(order, indent=1))
    cap_mb = int(args.cap.rstrip("G")) * 1024
    esm_host, esm_rate = setup_heavy(routers, out, events)
    loaders = heavy_loaders(esm_host, esm_rate, True)
    sampler = L.Sampler(out / "samples.jsonl", interval=30, extra=lambda: {k: STATE[k] for k in ("phase", "segment", "apps")})
    sampler.start()
    routes, excluded, added = {}, [], []
    STATE["phase"] = "ramp"
    oom0 = node_row().get("oom_kill", 0)
    stop_reason = None
    try:
        for b in range(0, len(order), args.batch):
            batch = order[b:b + args.batch]
            tb = time.time()
            for name in batch:
                if add_light(name, routers[name], args.light_rate, routes, loaders, events):
                    added.append(name)
                else:
                    excluded.append(name)
            STATE["apps"] = len(added)
            time.sleep(args.settle)
            t1 = time.time()
            win = {n: ld.window(t1 - args.settle, t1) for n, ld in loaders.items()}
            reqs = sum(w["requests"] for w in win.values())
            errs = sum(w["errors"] for w in win.values())
            node = node_row()
            try:
                inst = L.instances()
            except Exception:  # noqa: BLE001
                inst = []
            row = {"t": t1, "batch": b // args.batch, "light_apps": len(added), "excluded": len(excluded),
                   "instances": len(inst), "node": node, "requests": reqs, "errors": errs,
                   "err_apps": {n: (w["errors"], w["error_samples"][:1]) for n, w in win.items() if w["errors"]},
                   "batch_s": round(t1 - tb, 1)}
            jlog(out / "ramp.jsonl", row)
            L.log(f"ramp batch {row['batch']}: light={len(added)} excl={len(excluded)} inst={len(inst)} "
                  f"cur={node.get('current_mb')} anon={node.get('anon_mb')} rss={node.get('vmrss_mb')} "
                  f"avail={node.get('host_avail_mb')} oom={node.get('oom_kill')} err={errs}/{reqs}")
            if node.get("dead"):
                stop_reason = "node dead"
            elif node.get("oom_kill", 0) > oom0:
                stop_reason = "oom_kill"
            elif (node.get("current_mb") or 0) >= 0.92 * cap_mb:
                stop_reason = "memory.current >= 92% of cap"
            elif (node.get("host_avail_mb") or 1e9) < 4600:
                stop_reason = "host MemAvailable < 4.5 GB"
            elif reqs and errs / reqs > 0.01:
                stop_reason = f"error rate {errs}/{reqs} > 1%"
            if stop_reason:
                break
        time.sleep(args.settle)
        final = node_row()
    finally:
        for ld in loaders.values():
            ld.stop()
        sampler.stop()
    summary = {"cap": args.cap, "light_added": len(added), "excluded": excluded, "stop_reason": stop_reason,
               "routes": routes, "esm_rate": esm_rate, "final": final}
    (out / "ramp-summary.json").write_text(json.dumps(summary, indent=2))
    L.log("ramp done", stop_reason, len(added), "excluded", excluded)


def do_soak(args, routers, out, events):
    ramp = json.loads(Path(args.ramp).read_text())
    routes = ramp["routes"]
    order = [n for n in json.loads((Path(args.ramp).parent / "ramp-order.json").read_text())
             if n in routes or n in args.include][: args.count]
    esm_host, esm_rate = setup_heavy(routers, out, events, esm_rate=ramp["esm_rate"])
    loaders = heavy_loaders(esm_host, esm_rate, False)
    for name in order:
        upsert_entity(routers[name])
    for name in args.include:  # apps excluded in the ramp whose fixture state was prepared since
        host = routers[name]["spec"]["domains"][0]
        path, st, tried = choose_route(name, host)
        jlog(events, {"t": time.time(), "event": "include", "app": name, "route": path, "status": st, "tried": tried})
        if path is None:
            order.remove(name)
        else:
            routes[name] = {"path": path, "expect": st, "host": host}
    t0 = time.time()
    warmed = {}
    if args.parallel_warm:  # B17: start every light app at the same instant
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(len(order) or 1) as pool:
            futs = {n: pool.submit(L.request, "x", routes[n]["path"], timeout=180, host=routes[n]["host"]) for n in order}
            warmed = {n: f.result() for n, f in futs.items()}
        jlog(events, {"t": time.time(), "event": "parallel_warm", "count": len(order), "s": round(time.time() - t0, 1)})
    for name in order:  # warm each once, then start its loader with the status seen in the ramp
        r = warmed.get(name) or L.request("x", routes[name]["path"], timeout=180, host=routes[name]["host"])
        if r["status"] != routes[name]["expect"]:
            jlog(events, {"t": time.time(), "event": "warm_status_mismatch", "app": name, "status": r["status"],
                          "expect": routes[name]["expect"], "error": (r.get("error") or "")[:200]})
        loaders[name] = Loader(name, routes[name]["host"], routes[name]["path"], args.light_rate, expect=routes[name]["expect"])
    STATE["apps"] = len(order)
    jlog(events, {"t": time.time(), "event": "light_ready", "count": len(order), "s": round(time.time() - t0, 1)})
    L.log("light apps", len(order), "esm rate", esm_rate)
    sampler = L.Sampler(out / "samples.jsonl", interval=60, extra=lambda: {k: STATE[k] for k in ("phase", "segment", "apps")})
    sampler.start()
    STATE["phase"] = "load"
    start = time.time()
    s2z_at, purge_at, restart_at = set(args.s2z_after), set(args.purge_after), args.restart_after
    heavy_names = ["sse", "esm-astro"]
    try:
        for seg in range(args.segments):
            if sampler.disk_low:
                jlog(events, {"t": time.time(), "event": "disk_low_stop", "segment": seg})
                break
            STATE["segment"] = seg
            t0 = time.time()
            results, threads = {}, []
            for app, rate in HEAVY_ART.items():
                target = out / "art" / f"{app}-seg{seg}.json"
                target.parent.mkdir(exist_ok=True)
                th = threading.Thread(target=lambda a=app, r=rate, t=target: results.__setitem__(
                    a, L.artillery(a, L.HTTP_PORT, t, rate=r, duration=args.segment, host=L.domain(a), cpus=args.art_cpus)))
                th.start()
                threads.append(th)
            for th in threads:
                th.join()
            t1 = time.time()
            win = {n: ld.window(t0, t1) for n, ld in loaders.items()}
            row = {"segment": seg, "t0": t0, "t1": t1, "elapsed_min": round((t1 - start) / 60, 1),
                   "artillery": results, "loaders": win, "node": node_row()}
            jlog(out / "segments.jsonl", row)
            light = [w for n, w in win.items() if n not in heavy_names]
            L.log(f"seg {seg}", {a: (r.get("requests"), r.get("error_rate"), r.get("p95")) for a, r in results.items()},
                  {n: (win[n]["requests"], win[n]["errors"], win[n]["p95"]) for n in heavy_names},
                  "light", sum(w["requests"] for w in light), sum(w["errors"] for w in light),
                  {k: row["node"].get(k) for k in ("vmrss_mb", "anon_mb", "current_mb", "fds", "threads", "instances", "oom_kill")})
            if row["node"].get("dead"):
                jlog(events, {"t": time.time(), "event": "node_dead", "segment": seg, "sample": row["node"]})
                L.node_sh("start", memory_max=args.cap, cpus=args.cpus)
            if seg in purge_at:
                STATE["phase"] = "purge"
                before = L.sample()
                tp = time.time()
                res = L.edge_api("module", "purge-cache", "--memory")
                time.sleep(5)
                after = L.sample()
                jlog(events, {"t": tp, "event": "purge", "segment": seg, "rc": res.returncode,
                              "out": (res.stdout + res.stderr)[-400:], "before": before, "after": after})
                L.log("purge", res.returncode, {k: (before.get(k), after.get(k)) for k in ("vmrss_mb", "anon_mb", "current_mb")})
                STATE["phase"] = "load"
            if seg == restart_at or seg in s2z_at:
                kind = "restart" if seg == restart_at else "s2z"
                STATE["phase"] = kind
                for ld in loaders.values():
                    ld.pause()
                for ld in loaders.values():
                    ld.wait_idle()
                ts = time.time()
                before = L.sample()
                ev = {"t": ts, "event": kind, "segment": seg, "before": before}
                if kind == "restart":
                    ev["rc"] = L.node_sh("restart", memory_max=args.cap, cpus=args.cpus)
                    ev["restart_s"] = round(time.time() - ts, 1)
                else:
                    ev["to_empty_s"], ev["left"], ev["left_rows"] = wait_empty()
                ev["at_zero"] = L.sample()
                c2 = {}
                for app in list(HEAVY_ART) + ["sse"]:
                    r = L.request(app, L.APPS[app]["ready"], timeout=180)
                    c2[app] = {k: r.get(k) for k in ("status", "ttfb", "total", "error")}
                r = L.request("x", "/", timeout=180, host=esm_host)
                c2["esm-astro"] = {k: r.get(k) for k in ("status", "ttfb", "total", "error")}
                ev["c2_heavy"] = c2
                ev["resume_t"] = time.time()
                jlog(events, ev)
                L.log(kind, ev.get("to_empty_s", ev.get("restart_s")), ev.get("left"),
                      {a: (v["status"], v["ttfb"]) for a, v in c2.items()})
                for ld in loaders.values():
                    ld.resume()
                STATE["phase"] = "load"
        STATE["phase"] = "done"
        end = time.time() + 1
        totals = {n: ld.window(0, end) for n, ld in loaders.items()}
        # first request of each light app after each s2z/restart resume = its cold start
        resumes = [json.loads(l)["resume_t"] for l in (events).open() if '"resume_t"' in l]
        firsts = {}
        for rt in resumes:
            firsts[str(rt)] = {n: next(([r[2], r[3]] for r in ld.results if r[0] >= rt), None)
                               for n, ld in loaders.items()}
        (out / "summary.json").write_text(json.dumps({"cap": args.cap, "count": len(order), "esm_rate": esm_rate,
                                                       "light_rate": args.light_rate, "loader_totals": totals,
                                                       "first_after_resume": firsts,
                                                       "wall_min": round((time.time() - start) / 60, 1)}, indent=1))
        jlog(out / "loader-errors.jsonl", {n: [list(r) for r in ld.results if not r[1]][:300] for n, ld in loaders.items()})
    finally:
        for ld in loaders.values():
            ld.stop()
        sampler.stop()
    L.log("soak done")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("mode", choices=["ramp", "soak"])
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--cap", default="8G")
    ap.add_argument("--cpus", default="0-7")
    ap.add_argument("--art-cpus", default="8-11")
    ap.add_argument("--light-rate", type=float, default=0.5)
    ap.add_argument("--batch", type=int, default=10)
    ap.add_argument("--settle", type=int, default=75)
    ap.add_argument("--ramp", help="soak: ramp-summary.json to take routes and order from")
    ap.add_argument("--count", type=int, default=999)
    ap.add_argument("--include", type=json.loads, default=[])
    ap.add_argument("--segments", type=int, default=12)
    ap.add_argument("--segment", type=int, default=300)
    ap.add_argument("--s2z-after", type=json.loads, default=[2, 8, 11])
    ap.add_argument("--purge-after", type=json.loads, default=[4])
    ap.add_argument("--restart-after", type=int, default=5)
    ap.add_argument("--parallel-warm", action="store_true")
    args = ap.parse_args()
    # Health gate: DB-backed routers fail without the shared containers, so refuse to start.
    if subprocess.run([str(Path(__file__).resolve().parent / "dbs.sh"), "check"]).returncode != 0:
        sys.exit("manyapps.py: DB gate failed, not starting (run dbs.sh up)")
    out = args.out
    out.mkdir(parents=True, exist_ok=True)
    events = out / "events.jsonl"
    L.check_disk()
    routers = stage2_routers()
    (out / "routers.json").write_text(json.dumps(sorted(routers)))
    L.log(f"{len(routers)} stage-2 routers")
    lock = L.host_lock(f"WS-R2 manyapps {args.mode}", shared=True)
    lock.__enter__()
    try:
        start_node(args.cap, args.cpus, events)
        (do_ramp if args.mode == "ramp" else do_soak)(args, routers, out, events)
    finally:
        lock.__exit__(None, None, None)


if __name__ == "__main__":
    main()
