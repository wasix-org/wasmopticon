#!/usr/bin/env python3
"""B17 (AI agent, Claude): instance count and drains per minute around the 600 s rotation, from inst.jsonl (2 s samples).
t=0 is the start of the parallel warm (all light apps started at once). A drain = an instance id that disappears."""
import json, re, sys
from pathlib import Path
out = Path(sys.argv[1])
ev = [json.loads(l) for l in (out / "events.jsonl").open()]
warm = next(e for e in ev if e["event"] == "parallel_warm")
t0 = warm["t"] - warm["s"]
rows = [json.loads(l) for l in (out / "inst.jsonl").open()]
rows = [r for r in rows if "n" in r]
prev, gone, firstdrain = None, [], {}
for r in rows:
    ids = {i[0]: i for i in r["ids"]}
    for i in r["ids"]:
        if i[2] and i[0] not in firstdrain:
            firstdrain[i[0]] = r["t"]
    if prev is not None:
        gone += [(r["t"], prev[k]) for k in prev if k not in ids]
    prev = ids
rel = lambda t: t - t0
churn = len(gone)
# lifetime drains: instances that lived >= 300 s (the DB apps without their DB respawn every ~3 s and are excluded)
gone = [(t, i) for t, i in gone if i[1] and t - i[1] >= 300]
print(f"{out.name}: samples {len(rows)}, t=0 at parallel warm start; warm took {warm['s']} s")
print("instance count (max per 30 s) :")
buckets = {}
for r in rows:
    buckets.setdefault(int(rel(r["t"]) // 30), []).append(r["n"])
print("  " + " ".join(f"{b*30//60}:{b*30%60:02d}={max(v)}" for b, v in sorted(buckets.items()) if b >= 0))
late = [r["n"] for r in rows if rel(r["t"]) >= 420]
steady = [r["n"] for r in rows if 240 <= rel(r["t"]) < 420]
print(f"steady count (t 4-7 min) median {sorted(steady)[len(steady)//2] if steady else None}; peak t>=7 min {max(late) if late else None}")
per_min = {}
for t, _ in gone:
    per_min[int(rel(t) // 60)] = per_min.get(int(rel(t) // 60), 0) + 1
print(f"all ids gone {churn}, of which lived >= 300 s: {len(gone)}")
print("drains of long-lived instances per minute: " + " ".join(f"m{m}={c}" for m, c in sorted(per_min.items()) if m >= 0))
rot = sorted(rel(t) for t, i in gone if 480 <= rel(t) <= 900)
if rot:
    p = lambda q: rot[min(len(rot) - 1, int(q * len(rot)))]
    peak10 = max(sum(1 for x in rot if s <= x < s + 10) for s in range(480, 900))
    print(f"rotation window t=8-15 min: {len(rot)} drains, first {rot[0]:.0f}s last {rot[-1]:.0f}s, p10-p90 span {p(0.9)-p(0.1):.0f}s, max in any 10 s {peak10}")
draining_first = sorted(rel(t) for t in firstdrain.values() if 480 <= rel(t) <= 900)
if draining_first:
    print(f"marked draining t=8-15 min: {len(draining_first)}, {draining_first[0]:.0f}..{draining_first[-1]:.0f}s")
segs = [json.loads(l) for l in (out / "segments.jsonl").open()] if (out / "segments.jsonl").exists() else []
for s in segs:
    a = s.get("artillery", {})
    print(f"seg {s['segment']} t={rel(s['t0'])/60:.1f}-{rel(s['t1'])/60:.1f} min: " + " ".join(
        f"{k}: req {v.get('requests')} err {sum((v.get('errors') or {}).values())} p95 {v.get('p95')}" for k, v in a.items()))
for s in segs:
    for k, v in s.get("artillery", {}).items():
        if v.get("errors"):
            print("   ", s["segment"], k, "errors", v["errors"], "5xx", v.get("http_5xx"))
loads = []
for l in (out / "noise.log").open():
    m = re.search(r"load=([\d.]+)", l)
    if m:
        loads.append(float(m.group(1)))
print(f"host load1 max {max(loads) if loads else None}")

# ---- added for the all-DB rerun: drains per 10 s, per-app errors in/out of the rotation window
if rot:
    lo, hi = int(rot[0] // 10) * 10, int(rot[-1] // 10) * 10
    print("long-lived drains per 10 s (t s: n): " + " ".join(
        f"{s}:{sum(1 for x in rot if s <= x < s + 10)}" for s in range(lo, hi + 10, 10)))
    win = (t0 + rot[0] - 30, t0 + rot[-1] + 30)
    print(f"rotation window for error split: t={rot[0]-30:.0f}..{rot[-1]+30:.0f} s")
else:
    win = (0, 0)
summ = json.loads((out / "summary.json").read_text()) if (out / "summary.json").exists() else {}
tot = summ.get("loader_totals", {})
lerr = {}
if (out / "loader-errors.jsonl").exists():
    for l in (out / "loader-errors.jsonl").open():
        for n, rows_ in json.loads(l).items():
            lerr[n] = rows_
inside = {n: sum(1 for r in v if win[0] <= r[0] <= win[1]) for n, v in lerr.items()}
outside = {n: len(v) - inside[n] for n, v in lerr.items()}
nreq = sum(v["requests"] for v in tot.values())
print(f"loader apps {len(tot)}, requests {nreq}, errors {sum(v['errors'] for v in tot.values())}; "
      f"in rotation {sum(inside.values())}, outside {sum(outside.values())}")
for n in sorted(tot, key=lambda n: -tot[n]["errors"]):
    if tot[n]["errors"]:
        smp = (lerr.get(n) or [[None] * 5])[0]
        print(f"  {n}: req {tot[n]['requests']} err {tot[n]['errors']} (in rot {inside.get(n, 0)}, outside {outside.get(n, 0)}) first {smp[4]!s:.90}")
db_apps = [n for n in tot if any(k in n for k in ("maria", "postgres", "redis"))]
print(f"DB apps ({len(db_apps)}): requests {sum(tot[n]['requests'] for n in db_apps)}, errors outside rotation {sum(outside.get(n, 0) for n in db_apps)}, in rotation {sum(inside.get(n, 0) for n in db_apps)}")
for a in ("laravel", "fastapi-sql", "fastify", "sws"):
    per = []
    for s in segs:
        p = out / "art" / f"{a}-seg{s['segment']}.json"
        if p.exists():
            for it in json.loads(p.read_text()).get("intermediate", []):
                ts = int(it["firstMetricAt"]) / 1000
                bad = {k: v for k, v in it["counters"].items() if k.startswith("errors.") or k in ("http.codes.500", "http.codes.502", "http.codes.503", "http.codes.504")}
                if bad:
                    per.append(f"t={ts - t0:.0f}{'*' if win[0] <= ts <= win[1] else ''} {bad}")
    print(f"art {a} error periods (* = in rotation window): {per if per else 'none'}")
