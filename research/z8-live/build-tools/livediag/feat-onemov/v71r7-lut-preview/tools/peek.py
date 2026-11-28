#!/usr/bin/env python3
"""Read-only peek: python peek.py ADDR:LEN [ADDR:LEN ...] -> hex dump (DRAM 0xA00000000..0xA40000000, ROM 0x40000000..0x50000000 only)."""
import sys, json
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import livectl  # noqa

def ok(a, n):
    return (0xA00000000 <= a and a + n <= 0xA40000000) or (0x40000000 <= a and a + n <= 0x50000000)

t, p = livectl.connect()
try:
    out = {}
    for spec in sys.argv[1:]:
        a, n = spec.split(':'); a = int(a, 16); n = int(n, 0)
        if not ok(a, n) or n > 65536:
            raise SystemExit('refused ' + spec)
        out[hex(a)] = (p.debug.read_range(a, n) if n > 1000 else p.debug.read(a, n)).hex()
    print(json.dumps(out))
finally:
    try: t.__exit__(None, None, None)
    except Exception: pass
