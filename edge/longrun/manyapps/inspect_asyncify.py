#!/usr/bin/env python3
"""List Asyncify exports in core Wasm modules without compiling them."""

import hashlib
import json
import pathlib
import sys


def leb(data, pos):
    value = shift = 0
    while True:
        byte = data[pos]
        pos += 1
        value |= (byte & 127) << shift
        if byte < 128:
            return value, pos
        shift += 7


def exports(data):
    if data[:8] != b"\0asm\1\0\0\0":
        raise ValueError("not a core Wasm module")
    pos = 8
    while pos < len(data):
        section = data[pos]
        pos += 1
        length, pos = leb(data, pos)
        end = pos + length
        if section == 7:
            count, pos = leb(data, pos)
            result = []
            for _ in range(count):
                size, pos = leb(data, pos)
                result.append(data[pos : pos + size].decode("utf-8"))
                pos += size + 1  # name and external kind
                _, pos = leb(data, pos)  # index
            return result
        pos = end
    return []


for arg in sys.argv[1:]:
    path = pathlib.Path(arg)
    data = path.read_bytes()
    names = exports(data)
    print(json.dumps({
        "path": str(path),
        "bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "exports": len(names),
        "asyncify_exports": [name for name in names if "asyncify" in name.lower()],
    }))
