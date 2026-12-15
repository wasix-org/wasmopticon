#!/usr/bin/env python3
"""Diagnostic-only, exact-file PHPix WebC patch: fixed funcref table max +1."""
import hashlib
import sys
from pathlib import Path

if len(sys.argv) != 3:
    raise SystemExit('usage: mutate-phpix-table-max.py INPUT-0.3.1.webc OUTPUT.webc')
src, dst = map(Path, sys.argv[1:])
b = bytearray(src.read_bytes())
old = hashlib.sha256(b).hexdigest()
assert old == 'd2d30af332fe34d8190a086174a3961906b5f752e1e740f9092f35ffa0ac9050', old
assert b[1540:1548] == b'\0asm\1\0\0\0'
# The single table section in this atom encodes count=1, funcref, limits flag=1,
# min=20,759 and max=20,759. Change only the first byte of max's LEB128.
assert b[1540 + 36212:1540 + 36221] == bytes.fromhex('01700197a20197a201')
b[1540 + 36218] = 0x98
new = hashlib.sha256(b).hexdigest()
assert new == 'ac74b895e258dc52c6a5f2c05fb8e5d7b42d3982e43b79c0dea3ae1bc77bdba5', new
dst.write_bytes(b)
print(new)
