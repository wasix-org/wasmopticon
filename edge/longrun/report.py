#!/usr/bin/env python3
"""Markdown load table from EV/load/<app>/<mode>-r<rate>.json (AI-written)."""
import re
import sys
from pathlib import Path

import lrlib as L

root = Path(sys.argv[1]) if len(sys.argv) > 1 else L.EVIDENCE / "load"
print("| App | Rate/s | direct p95 / err | proxy p95 / err | v2 p95 / err |")
print("| --- | --- | --- | --- | --- |")
for appdir in sorted(p for p in root.iterdir() if p.is_dir()):
    cells = {}
    for f in appdir.glob("*-r*.json"):
        m = re.match(r"(\w+)-r([\d.]+)\.json$", f.name)
        if m:
            s = L.summarize(f)
            err = s.get("error_rate")
            cells[(float(m[2]), m[1])] = "no report" if s.get("error") else \
                f"{s['p95']} ms / {err:.1%}" + (f" ({s['http_5xx']}×5xx)" if s.get("http_5xx") else "")
    for rate in sorted({r for r, _ in cells}):
        row = [cells.get((rate, mode), "–") for mode in ("direct", "proxy", "v2")]
        print(f"| {appdir.name} | {rate:g} | " + " | ".join(row) + " |")
