#!/usr/bin/env python3
"""Read-only high-frequency V71.7-r12 EVF frame-cadence & micro-stutter sampler.

100% READ-ONLY DRAM/ROM ACCESS ONLY (DRAM 0xA00000000..0xA40000000 and
ROM 0x40000000..0x50000000). Never writes memory, never reads hardware MMIO.
"""
from __future__ import annotations

import argparse
import json
import struct
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import livectl  # noqa: E402

ADDR_BUILD_ID         = 0x401FE060
ADDR_STOCK_ROOTS      = 0xA032B50C8
V71R7_DRAM_ANCHOR_VA  = 0xA11640000

MAGIC_ANCHOR = 0x56373137  # "V717"
MAGIC_LAYER0 = 0x4C305637  # "L0V7"
MAGIC_UI     = 0x4C50554B  # "LPUK"
MAGIC_FILMSIM = 0x46535231  # "FSR1"


def valid_ram(a: int, n: int = 8) -> bool:
    return (a & 3) == 0 and 0xA00000000 <= a and (a + n) <= 0xA40000000


def valid_read_addr(a: int, n: int) -> bool:
    if n <= 0:
        return False
    if 0xA00000000 <= a and (a + n) <= 0xA40000000:
        return True
    if 0x40000000 <= a and (a + n) <= 0x50000000:
        return True
    return False


def resolve_fs_ptr(rm) -> int:
    q = lambda a: struct.unpack("<Q", rm(a, 8))[0]
    root = q(ADDR_STOCK_ROOTS + 16)
    if not valid_ram(root, 664 * 96):
        return 0
    core = q(root + 663 * 96 + 80)
    if not valid_ram(core, 2536):
        return 0
    reg = q(core + 2528)
    if not valid_ram(reg, 16):
        return 0
    ui = q(reg + 8)
    if not valid_ram(ui, 38432):
        return 0
    if struct.unpack("<I", rm(ui, 4))[0] != MAGIC_UI:
        return 0
    fs = q(ui + 38424)
    if not valid_ram(fs, 9544):
        return 0
    if struct.unpack("<I", rm(fs, 4))[0] != MAGIC_FILMSIM:
        return 0
    return fs


def main() -> None:
    ap = argparse.ArgumentParser(description="Read-only high-frequency EVF cadence sampler")
    ap.add_argument("--secs", type=float, default=15.0, help="Capture duration in seconds")
    ap.add_argument("--out", type=Path, required=True, help="Output JSON path")
    ap.add_argument("--l0-only", action="store_true",
                    help="Only read l0_ptr (432 B) per iteration for maximum USB Hz")
    args = ap.parse_args()

    t, p = livectl.connect()
    try:
        def rm(addr: int, n: int) -> bytes:
            if not valid_read_addr(addr, n):
                raise ValueError(f"Refused non-DRAM/ROM read: {hex(addr)} len={n}")
            return p.debug.read(addr, n)

        bid = struct.unpack("<I", rm(ADDR_BUILD_ID, 4))[0]
        anc = rm(V71R7_DRAM_ANCHOR_VA, 56)
        anc_magic, anc_flags, lut_ptr, l0_ptr, menu_ptr, permit, gen, xm6_ptr = struct.unpack_from(
            "<IIQQQIIQ", anc, 0
        )
        if anc_magic != MAGIC_ANCHOR:
            raise RuntimeError(f"Bad anchor magic: {hex(anc_magic)}")
        if not valid_ram(l0_ptr, 11496):
            raise RuntimeError(f"Invalid l0_ptr: {hex(l0_ptr)}")

        l0_hdr = rm(l0_ptr, 8)
        l0_magic, l0_size = struct.unpack("<II", l0_hdr)
        if l0_magic != MAGIC_LAYER0:
            raise RuntimeError(f"Bad Layer0 magic: {hex(l0_magic)}")
        tail_len = 88 if l0_size >= 11512 else 72
        if not valid_ram(l0_ptr + 11424, tail_len):
            raise RuntimeError(f"Invalid l0 tail range: {hex(l0_ptr + 11424)}+{tail_len}")

        has_xm6 = valid_ram(xm6_ptr, 72)
        fs_ptr = resolve_fs_ptr(rm)
        has_fs = valid_ram(fs_ptr, 9544)

        samples = []
        t0 = time.perf_counter()
        while True:
            ts = time.perf_counter() - t0
            if ts >= args.secs:
                break

            raw = rm(l0_ptr, 432)
            tail = None
            xh = None
            fh = None
            if not args.l0_only:
                tail = rm(l0_ptr + 11424, tail_len)
                if has_xm6:
                    xh = rm(xm6_ptr + 48, 24)
                if has_fs:
                    fh = rm(fs_ptr + 9528, 16)
            read_ms = round((time.perf_counter() - t0 - ts) * 1000.0, 3)

            m = raw[8:424]
            u32 = lambda o: struct.unpack_from("<I", m, o)[0]
            i32 = lambda o: struct.unpack_from("<i", m, o)[0]
            u64 = lambda o: struct.unpack_from("<Q", m, o)[0]
            pool_waits, pool_wait_ok = struct.unpack_from("<II", raw, 424)

            rec = {
                "t": round(ts, 6),
                "read_ms": read_ms,
                "hw_current": i32(8),
                "active_banks_mask": u32(12),
                "disp_calls": u32(16),
                "disp_substituted": u32(20),
                "disp_kept_current": u32(24),
                "disp_stock_pass": u32(28),
                "disp_rejects": u32(32),
                "vsync_ticks": u32(36),
                "banks_retired": u32(40),
                "enqueue_seen": u32(44),
                "enqueue_copied": u32(48),
                "enqueue_skipped_busy": u32(52),
                "enqueue_content_changed": u32(60),
                "copy_us": u32(64),
                "grades": u32(72),
                "grade_us": u32(76),
                "grade_timeouts": u32(84),
                "display_mode": u32(88),
                "last_latency_us": u32(96),
                "max_latency_us": u32(100),
                "last_interframe_ms": u32(104),
                "max_interframe_ms": u32(108),
                "distinct_sources": u32(112),
                "repeated_sources": u32(116),
                "errors": u32(120),
                "source_lag": u32(176),
                "step_bursts": u32(196),
                "last_captured_ms": u64(200),
                "last_presented_ms": u64(208),
                "last_source_stamp": u64(216),
                "vsync_seq": u64(240),
                "last_graded_ms": u64(248),
                "last_presented_generation": u64(256),
                "active_route": u32(272),
                "lcd_substituted": u32(276),
                "evf_substituted": u32(280),
                "fps_milli": u32(288),
                "capture_aborts": u32(292),
                "evf_hw_current": i32(300),
                "evf_vsync_seq": u64(304),
                "wait_no_source": u32(328),
                "wait_no_bank": u32(332),
                "vsync_claim_misses": u32(336),
                "last_sleep_us": u32(344),
                "frame_us": u32(352),
                "max_frame_us": u32(356),
                "overlapped_frames": u32(360),
                "jpeg_pauses": u32(364),
                "deferred_joins": u32(368),
                "last_copy_us": u32(376),
                "last_lut_us": u32(380),
                "last_hdf_us": u32(384),
                "last_grain_us": u32(388),
                "last_clean_us": u32(392),
                "live_reuse_hits": u32(396),
                "live_reuse_misses": u32(400),
                "force_retires": u32(408),
                "pool_lock_waits": pool_waits,
                "pool_lock_wait_ok": pool_wait_ok,
            }

            if tail is not None:
                ema, slow, fast, pace, _pad, ticket, _rsv = struct.unpack_from("<IBBBBII", tail, 0)
                (ws, wsrc, wsub, wab, penter, pskip, psw, tdrop, trec, lskip) = struct.unpack_from(
                    "<QQIIQIIIIQ", tail, 16
                )
                rec.update({
                    "evf_ema_frame_us": ema,
                    "evf_slow_streak": slow,
                    "evf_fast_streak": fast,
                    "evf_pace_30": pace,
                    "evf_pace_ticket": ticket,
                    "evf_win_start_ms": ws,
                    "evf_win_src_head": wsrc,
                    "evf_win_sub_start": wsub,
                    "evf_win_aborts_start": wab,
                    "evf_pace_enter_ms": penter,
                    "evf_pace_skips": pskip,
                    "evf_pace_switches": psw,
                    "lag0_tear_drops": tdrop,
                    "lag0_recycled_skips": trec,
                    "evf_last_skip_gen": lskip,
                })
                if len(tail) >= 88:
                    bo, pf, pw, _p0, _p1, _p2, csig = struct.unpack_from("<IIBBBBI", tail, 72)
                    rec.update({
                        "evf_probe_backoff_ms": bo,
                        "evf_probe_fails": pf,
                        "evf_probe_warmed": pw,
                        "evf_pace_cfg_sig": csig,
                    })

            if xh is not None:
                rec["xm6_last_dsp_status"] = struct.unpack_from("<I", xh, 0)[0]
                rec["xm6_last_live_us"] = struct.unpack_from("<I", xh, 8)[0]
                rec["xm6_live_ok"] = struct.unpack_from("<I", xh, 16)[0]
                rec["xm6_fallback_cnt"] = struct.unpack_from("<I", xh, 20)[0]

            if fh is not None:
                rec["fs_l0_feed_last_push_us"] = struct.unpack_from("<Q", fh, 0)[0]
                rec["fs_l0_feed_pushes"] = struct.unpack_from("<Q", fh, 8)[0]

            samples.append(rec)

        dur = samples[-1]["t"] - samples[0]["t"] if len(samples) > 1 else args.secs
        payload = {
            "sampler": "r12_cadence-v1",
            "mode": "l0_only" if args.l0_only else "full_4read",
            "build_id": hex(bid),
            "l0_ptr": hex(l0_ptr),
            "l0_size": l0_size,
            "xm6_ptr": hex(xm6_ptr) if has_xm6 else None,
            "fs_ptr": hex(fs_ptr) if has_fs else None,
            "requested_secs": args.secs,
            "actual_dur_s": round(dur, 4),
            "sample_count": len(samples),
            "sample_hz": round(len(samples) / max(dur, 1e-6), 2),
            "samples": samples,
        }
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(payload), encoding="utf-8")
        print(
            f"SAVED: {args.out} build={hex(bid)} mode={payload['mode']} "
            f"N={len(samples)} dur={dur:.2f}s rate={payload['sample_hz']}Hz",
            flush=True,
        )
    finally:
        try:
            t.__exit__(None, None, None)
        except Exception:
            pass


if __name__ == "__main__":
    main()
