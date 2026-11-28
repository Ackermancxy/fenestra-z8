#!/usr/bin/env python3
"""Read-only fast sampler of V71.7-r11 Layer0 counters (DRAM only, no MMIO)."""
import argparse, json, struct, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import livectl  # noqa

ANCHOR = 0xA11640000
BUILD = 0x401FE060

def ok(a, n):
    return (0xA00000000 <= a and a + n <= 0xA40000000) or (0x40000000 <= a and a + n <= 0x50000000)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--secs", type=float, default=20)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    t, p = livectl.connect()
    try:
        def rm(addr, n):
            if not ok(addr, n):
                raise ValueError(hex(addr))
            return p.debug.read(addr, n)
        bid = struct.unpack("<I", rm(BUILD, 4))[0]
        anc = rm(ANCHOR, 48)
        l0 = struct.unpack_from("<Q", anc, 16)[0]
        xm = struct.unpack_from("<Q", anc, 40)[0]
        assert ok(l0, 11496) and ok(xm, 680)
        out = []
        t0 = time.monotonic()
        while time.monotonic() - t0 < a.secs:
            ts = time.monotonic() - t0
            raw = rm(l0, 464)
            tail = rm(l0 + 11424, 72)
            xh = rm(xm + 48, 24)
            m = raw[8:]
            u32 = lambda o: struct.unpack_from("<I", m, o)[0]
            u64 = lambda o: struct.unpack_from("<Q", m, o)[0]
            ema, slow, fast, pace = struct.unpack_from("<IBBB", tail, 0)
            (ws, wsrc, wsub, wab, penter, pskip, psw, tdrop, trec, lskip) = struct.unpack_from("<QQIIQIIIIQ", tail, 16)
            out.append({
                "t": round(ts, 4),
                "seen": u32(44), "copied": u32(48), "grades": u32(72),
                "evf_sub": u32(280), "kept": u32(24), "disp": u32(16), "vsync": u32(36),
                "evf_vsync": u64(304), "ovl": u32(360), "wait_src": u32(328),
                "frame": u32(352), "copy": u32(376), "lut": u32(380), "hdf": u32(384), "grain": u32(388),
                "lat": u32(96), "ifr": u32(104), "sleep": u32(344), "fps": u32(288),
                "dmode": u32(88), "route": u32(272), "lag": u32(176),
                "pool_waits": struct.unpack_from("<I", raw, 424)[0],
                "presented_ms": u64(208), "captured_ms": u64(200),
                "ema": ema, "slow": slow, "fast": fast, "pace": pace,
                "win_start": ws, "win_src": wsrc, "win_sub": wsub, "pace_enter": penter,
                "pskip": pskip, "psw": psw,
                "xm6_live_us": struct.unpack_from("<I", xh, 8)[0],
                "xm6_ok": struct.unpack_from("<I", xh, 16)[0],
            })
        a.out.write_text(json.dumps({"build": hex(bid), "l0": hex(l0), "samples": out}))
        print("build", hex(bid), "samples", len(out), "rate", round(len(out) / a.secs, 1), "Hz")
    finally:
        try:
            t.__exit__(None, None, None)
        except Exception:
            pass

if __name__ == "__main__":
    main()
