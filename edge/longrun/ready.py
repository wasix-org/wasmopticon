#!/usr/bin/env python3
"""Upsert every lr-* router and check each app becomes ready (dry run; AI-written)."""
import sys
import lrlib as L

apps = sys.argv[1:] or [a for a in L.APPS if a != "django"]
for app in apps:
    L.upsert(app)
for app in apps:
    try:
        r = L.wait_ready(app, timeout=240)
        r.pop("body", None)
        L.log(app, "ready", r)
    except Exception as error:  # noqa: BLE001
        L.log(app, "FAIL", error)
L.log("instances", len(L.instances()), "sample", L.sample())
