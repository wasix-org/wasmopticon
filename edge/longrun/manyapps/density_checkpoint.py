#!/usr/bin/env python3
"""Compare resident memory for identical and distinct staged WebCs.

Start the capped node first, then set the same EDGE_* and DENSITY_OUT variables
as density.py. The operator can perform a controlled memory.reclaim test after
this script finishes; it is deliberately not automatic.
"""

import json
import time

import density


def main():
    out = density.OUT / "checkpoint.jsonl"
    out.write_text("")

    def write(row):
        with out.open("a") as handle:
            handle.write(json.dumps(row) + "\n")

    def capture(label):
        row = density.sample(label)
        write({"event": "sample", **row})
        print(label, row["instances"], row["memory_current"], flush=True)
        return row

    def warm(name, cls):
        density.upsert(name, density.SOURCES[cls])
        row = density.request(name)
        write({"event": "request", **row})
        if not row["ok"]:
            raise RuntimeError(row)

    capture("idle")
    warm("density-static-check-a", "static")
    capture("one_sws")
    warm("density-static-check-b", "static")
    capture("two_same_sws")
    warm("density-python-check-c", "python")
    capture("two_sws_one_distinct_python")

    # The last-instance TTL is 60 s; let it drain and verify via the node API.
    time.sleep(70)
    capture("after_70s")
    for _ in range(24):
        if capture("waiting_for_zero")["instances"] == 0:
            break
        time.sleep(5)
    else:
        raise RuntimeError("instances did not drain within 190 seconds")
    time.sleep(60)
    capture("zero_plus_60s")
    write(
        {"event": "purge", "response": density.api("module", "purge-cache", "--memory")}
    )
    capture("after_purge")
    time.sleep(60)
    capture("after_purge_60s")


if __name__ == "__main__":
    main()
