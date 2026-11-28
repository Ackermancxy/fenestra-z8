#!/usr/bin/env python3
"""Read-only V71.7-r12 EVF judder sampler (DRAM/ROM reads only, no MMIO, no writes).

Every iteration reads the Layer0 metrics block (432 B); every 4th iteration also
reads the 88 B pacer tail. ~30 Hz over USB, enough to see repeat/skip pairs
(disp_kept_current vs graded-but-never-shown generations) and latency flips.
"""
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
    ap.add_argument("--secs", type=float, default=30)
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
        assert ok(l0, 11512)
        out = []
        t0 = time.perf_counter()
        it = 0
        while time.perf_counter() - t0 < a.secs:
            ts = time.perf_counter() - t0
            raw = rm(l0, 432)
            m = raw[8:]
            u32 = lambda o: struct.unpack_from("<I", m, o)[0]
            u64 = lambda o: struct.unpack_from("<Q", m, o)[0]
            rec = {
                "t": round(ts, 4),
                "seen": u32(44), "grades": u32(72), "sub": u32(280), "kept": u32(24),
                "disp": u32(16), "evf_vs": u64(304), "gen": u64(256), "ovl": u32(360),
                "lat": u32(96), "ifr": u32(104), "frame": u32(352), "copy": u32(376),
                "lut": u32(380), "hdf": u32(384), "sleep": u32(344), "route": u32(272),
                "lag": u32(176), "dmode": u32(88), "wait_src": u32(328),
                "cap_ms": u64(200), "pres_ms": u64(208),
                # r14: stock-pass flashes (display_claim miss), bank waits, vsync claim misses
                "stock": u32(28), "rej": u32(32), "wnb": u32(332), "vcm": u32(336),
            }
            if it % 4 == 0:
                tail = rm(l0 + 11424, 88)
                ema, slow, fast, pace = struct.unpack_from("<IBBB", tail, 0)
                (ws, wsrc, wsub, wab, penter, pskip, psw, tdrop, trec, lskip) = struct.unpack_from("<QQIIQIIIIQ", tail, 16)
                bo, pf, pw = struct.unpack_from("<IIB", tail, 72)
                rec.update({"pace": pace, "psw": psw, "pskip": pskip, "pfail": pf,
                            "backoff": bo, "warm": pw, "penter": penter})
            out.append(rec)
            it += 1
        a.out.write_text(json.dumps({"build": hex(bid), "l0": hex(l0), "samples": out}))
        print("build", hex(bid), "samples", len(out), "rate", round(len(out) / a.secs, 1), "Hz")
    finally:
        try:
            t.__exit__(None, None, None)
        except Exception:
            pass


if __name__ == "__main__":
    main()
