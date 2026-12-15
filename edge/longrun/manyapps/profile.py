#!/usr/bin/env python3
"""Capture resident memory and memfd attribution for a running density node."""

import collections
import hashlib
import json
import os
import pathlib
import re
import sys
import time

state = pathlib.Path(os.environ.get("EDGE_STATE", ".bench-state"))
base = int(os.environ.get("EDGE_PORT_BASE", "12000"))
cg = pathlib.Path(os.environ.get("PROFILE_CGROUP", f"/sys/fs/cgroup/system.slice/wasmopticon-edge-{base}.service"))
pid = int(os.environ.get("PROFILE_PID") or (state / "node.pid").read_text())
proc = pathlib.Path(f"/proc/{pid}")


def fields(path):
    result = {}
    for line in path.read_text().splitlines():
        parts = line.replace(":", " ", 1).split()
        if len(parts) >= 2 and parts[1].isdigit():
            result[parts[0]] = int(parts[1])
    return result


smaps = collections.defaultdict(lambda: collections.Counter())
guest_memory_tails = collections.Counter()
group = None
image_end = None
is_guest_tail = False
header = re.compile(r"^([0-9a-f]+)-([0-9a-f]+) ([rwxps-]{4}) ([0-9a-f]+) ([0-9a-f]+:[0-9a-f]+) ([0-9]+)(?:\s+(.*))?$")
vmas = []
for line in (proc / "smaps").read_text().splitlines():
    match = header.match(line)
    if match:
        start, end, perms, offset, device, inode, path = match.groups()
        name = path or "[anonymous]"
        is_guest_tail = image_end == start and name == "[anonymous]" and perms == "rw-p"
        if is_guest_tail:
            guest_memory_tails["mappings"] += 1
        image_end = end if "memfd:wasixv2-image" in name else None
        if "memfd:wasixv2-image" in name:
            group = "wasixv2-image"
        elif "memfd:wasixv2-shm" in name:
            group = "wasixv2-shm"
        elif name.startswith("["):
            group = name
        elif name == "[anonymous]":
            group = name
        else:
            group = "other-file"
        smaps[group]["mappings"] += 1
        vmas.append({"start": start, "end": end, "perms": perms, "offset": offset,
                     "device": device, "inode": inode, "path": name, "group": group})
    elif group and ":" in line:
        key, value = line.split(":", 1)
        if key in ("Size", "Rss", "Pss", "Pss_Anon", "Pss_File", "Pss_Shmem", "Private_Dirty", "Private_Clean", "Shared_Dirty", "Shared_Clean", "Anonymous", "Swap"):
            size = int(value.split()[0])
            smaps[group][key] += size
            vmas[-1][key] = size
            if is_guest_tail:
                guest_memory_tails[key] += size

fds = collections.defaultdict(lambda: {"count": 0, "allocated_bytes": 0, "logical_bytes": 0})
image_hashes = []
seen = set()
for path in (proc / "fd").iterdir():
    try:
        name = os.readlink(path)
        if "memfd:" not in name:
            continue
        stat = path.stat()
        key = (stat.st_dev, stat.st_ino)
        if key in seen:
            continue
        seen.add(key)
        group = name.split("memfd:", 1)[1].split(" ", 1)[0]
        fds[group]["count"] += 1
        fds[group]["allocated_bytes"] += stat.st_blocks * 512
        fds[group]["logical_bytes"] += stat.st_size
        if group == "wasixv2-image" and len(image_hashes) < 4:
            digest = hashlib.sha256()
            with path.open("rb") as handle:
                while chunk := handle.read(1024 * 1024):
                    digest.update(chunk)
            image_hashes.append({"inode": stat.st_ino, "sha256": digest.hexdigest()})
    except (FileNotFoundError, PermissionError):
        pass

threads = collections.Counter()
for path in (proc / "task").iterdir():
    try:
        threads[(path / "comm").read_text().strip()] += 1
    except FileNotFoundError:
        pass

print(json.dumps({
    "timestamp": time.time(),
    "label": sys.argv[1] if len(sys.argv) > 1 else "sample",
    "pid": pid,
    "memory_current": int((cg / "memory.current").read_text()),
    "memory_stat": {k: v for k, v in fields(cg / "memory.stat").items() if k in ("anon", "file", "shmem", "inactive_file", "active_file", "file_mapped", "kernel_stack", "pagetables")},
    "smaps_rollup_kb": {k: v for k, v in fields(proc / "smaps_rollup").items() if k in ("Rss", "Pss", "Pss_Anon", "Pss_File", "Pss_Shmem", "Private_Dirty", "Anonymous")},
    "mapping_groups_kb": smaps,
    "mapping_total_kb": {key: sum(group.get(key, 0) for group in smaps.values()) for key in ("Size", "Rss", "Pss", "Private_Dirty", "Anonymous")},
    "vmas": vmas if os.environ.get("PROFILE_VMAS") == "1" else None,
    "guest_memory_tails_kb": guest_memory_tails,
    "memfds": fds,
    "image_hashes": image_hashes,
    "thread_comm": threads,
}, sort_keys=True))
