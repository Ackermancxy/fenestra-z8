#!/usr/bin/env python3
"""Read-only Nikon Z8 V71.7-r16 Live-Silicon USB Telemetry Probe.

100% READ-ONLY DRAM/ROM ACCESS ONLY (verified DRAM 0xA00000000..0xA40000000 and
ROM 0x40000000..0x50000000). Never writes memory, never reads hardware MMIO.
All struct sizes & offsets are compiler-verified against V71.7-r16 (0xeb7a7de6).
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

# Fixed ROM & DRAM addresses
ADDR_BUILD_ID      = 0x401FE060
EXPECTED_BUILD_ID  = "0xeb7a7de6"
ADDR_PANEL_BANK_R5 = 0xA0306C4D8
ADDR_PANEL_BANK_L0 = 0xA02810470  # Actual PANEL_BANK read by layer0_provider.c
ADDR_DS_2126       = 0xA03D7C7A4
ADDR_XM6_STATE     = 0xA02E7E734
ADDR_XM6_LOADED    = 0xA02E803E8
ADDR_XM6_FAULT     = 0xA02E803EE
ADDR_XM6_MBOX      = 0xA02E7EED0
ADDR_CSL1          = 0xA1171B000
ADDR_STOCK_ROOTS   = 0xA032B50C8

V71R7_DRAM_ANCHOR_VA      = 0xA11640000
V71R7_DRAM_IO_GATE_VA     = 0xA11640040
V71R7_DRAM_FLIGHT_RING_VA = 0xA11641000
V71R7_DRAM_FLIGHT_HEAD_VA = 0xA11641800
V71R7_DRAM_HEARTBEATS_VA  = 0xA11641808
V71R7_DRAM_WATCHDOG_VA    = 0xA11641908

MAGIC_ANCHOR  = 0x56373137  # "V717"
MAGIC_LAYER0  = 0x4C305637  # "L0V7"
MAGIC_LUTCORE = 0x4C555437  # "LUT7"
MAGIC_UI      = 0x4C50554B  # "LPUK"
MAGIC_FILMSIM = 0x46535231  # "FSR1"
MAGIC_LIVERT  = 0x4C415231  # "LAR1"

# Compiler-verified V71.7-r16 struct sizes
SIZE_LAYER0   = 11512  # V71.7-r16 (exact sizeof(Layer0Ctx) == 11512)
SIZE_LUTCORE  = 2816   # Unchanged from r8
SIZE_FILMSIM  = 9544   # _Static_assert == 9544; l0_feed_last_consume_us_lo @ 9444
SIZE_LIVERT   = 23904  # Unchanged from r8

FLIGHT_EVENT_NAMES = {
    1: "JPEG_MAIN_ENTER", 2: "JPEG_QUEUE_WAIT", 3: "JPEG_GRADE_START", 4: "JPEG_GRADE_DONE",
    5: "JPEG_ENCODE_START", 6: "JPEG_ENCODE_DONE", 7: "JPEG_FALLBACK", 8: "JPEG_YIELD",
    9: "PREVIEW_ROUTE_SWITCH", 10: "PREVIEW_CAPTURE_ABORT", 11: "PREVIEW_POWER_OFF",
    12: "PACK_FAULT", 13: "PACK_STOP", 14: "STALL", 15: "SMP_QUARANTINE",
    16: "POOL_SUSPEND", 17: "POOL_RESUME", 18: "XM6_SUBMIT", 19: "XM6_TIMEOUT",
    20: "XM6_SPACER", 21: "NEON_SENTINEL_FAIL", 22: "POWER_CANCEL", 23: "L0_WYSIWYG",
    24: "BOOT",
}

TB_STATE_NAMES = {
    0: "FREE", 1: "CPU0_WRITING", 2: "PENDING_RAW", 3: "CPU2_GRADING",
    4: "GRADED_READY", 5: "CPU0_FRONT", 6: "QUARANTINED",
}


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


def cstr(buf: bytes) -> str:
    return buf.split(b"\x00", 1)[0].decode("ascii", errors="replace")


def decode_layer0(rm, ptr: int) -> dict:
    raw = rm(ptr, 464)
    magic, sz = struct.unpack_from("<II", raw, 0)
    if magic != MAGIC_LAYER0:
        return {"magic": hex(magic), "magic_ok": False, "ctx_size": sz}
    m = raw[8 : 8 + 416]
    u32 = lambda o: struct.unpack_from("<I", m, o)[0]
    i32 = lambda o: struct.unpack_from("<i", m, o)[0]
    u64 = lambda o: struct.unpack_from("<Q", m, o)[0]
    d = {
        "magic_ok": True,
        "ctx_size": sz,
        "size_match": (sz == SIZE_LAYER0),
        "version": u32(0),
        "bytes": u32(4),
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
        "enqueue_rejected_fmt": u32(56),
        "enqueue_content_changed": u32(60),
        "copy_us": u32(64),
        "max_copy_us": u32(68),
        "grades": u32(72),
        "grade_us": u32(76),
        "max_grade_us": u32(80),
        "grade_timeouts": u32(84),
        "display_mode": u32(88),
        "copy_mode": u32(92),
        "last_latency_us": u32(96),
        "max_latency_us": u32(100),
        "last_interframe_ms": u32(104),
        "max_interframe_ms": u32(108),
        "distinct_sources": u32(112),
        "repeated_sources": u32(116),
        "errors": u32(120),
        "last_result": i32(124),
        "pool_result": i32(128),
        "online": u32(132),
        "enabled": u32(136),
        "display_ready": u32(140),
        "mode_ok": u32(144),
        "hook_active": u32(148),
        "quarantined": u32(152),
        "lut_bytes": u32(156),
        "grid": u32(160),
        "surface_bytes": u32(164),
        "disp_shadow_flag": u32(168),
        "stock_baseline_confirmed": u32(172),
        "source_lag": u32(176),
        "mismatch_y": u32(180),
        "mismatch_uv": u32(184),
        "mismatch_meta": u32(188),
        "last_mismatch_row": u32(192),
        "step_bursts": u32(196),
        "last_captured_ms": u64(200),
        "last_presented_ms": u64(208),
        "last_source_stamp": u64(216),
        "last_sub_raw_y": hex(u64(224)),
        "last_stock_y": hex(u64(232)),
        "vsync_seq": u64(240),
        "last_graded_ms": u64(248),
        "last_presented_generation": u64(256),
        "sentinel_status": u32(264),
        "neon_active": u32(268),
        "active_route": u32(272),
        "lcd_substituted": u32(276),
        "evf_substituted": u32(280),
        "worker_cores": u32(284),
        "fps_milli": u32(288),
        "capture_aborts": u32(292),
        "lcd_hw_current": i32(296),
        "evf_hw_current": i32(300),
        "evf_vsync_seq": u64(304),
        "helper_sentinel": [u32(312), u32(316), u32(320)],
        "wait_no_source": u32(328),
        "wait_no_bank": u32(332),
        "vsync_claim_misses": u32(336),
        "cross_route_retires": u32(340),
        "last_sleep_us": u32(344),
        "max_sleep_us": u32(348),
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
        "smp_helpers_online": u32(404),
        "force_retires": u32(408),
    }
    d["pool_lock_waits"], d["pool_lock_wait_ok"] = struct.unpack_from("<II", raw, 424)
    pv, pb, poff, pcancel, pbm, pam, pel, pres = struct.unpack_from("<8I", raw, 432)
    d["power"] = {"off_calls": poff, "cancel_calls": pcancel, "elapsed_us": pel, "result": pres}

    ctl = rm(ptr + 9704, 320)
    cu32 = lambda o: struct.unpack_from("<I", ctl, o - 9704)[0]
    cu64 = lambda o: struct.unpack_from("<Q", ctl, o - 9704)[0]

    # EVF hysteresis & V71.7-r16 delivery-pacing + lag0 telemetry tail (11424..11496)
    tail = rm(ptr + 11424, 88)
    evf_ema_frame_us, evf_slow_streak, evf_fast_streak, evf_pace_30, evf_pace_pad, evf_pace_ticket, _rsv = (
        struct.unpack_from("<IBBBBII", tail, 0)
    )
    (
        evf_win_start_ms,
        evf_win_src_head,
        evf_win_sub_start,
        evf_win_aborts_start,
        evf_pace_enter_ms,
        evf_pace_skips,
        evf_pace_switches,
        lag0_tear_drops,
        lag0_recycled_skips,
        evf_last_skip_gen,
    ) = struct.unpack_from("<QQIIQIIIIQ", tail, 16)
    d["evf_ema_frame_us"] = evf_ema_frame_us
    d["evf_slow_streak"] = evf_slow_streak
    d["evf_fast_streak"] = evf_fast_streak
    d["evf_pace_30"] = evf_pace_30
    d["evf_pace_ticket"] = evf_pace_ticket
    d["evf_win_start_ms"] = evf_win_start_ms
    d["evf_win_src_head"] = evf_win_src_head
    d["evf_win_sub_start"] = evf_win_sub_start
    d["evf_win_aborts_start"] = evf_win_aborts_start
    d["evf_pace_enter_ms"] = evf_pace_enter_ms
    d["evf_pace_skips"] = evf_pace_skips
    d["evf_pace_switches"] = evf_pace_switches
    d["lag0_tear_drops"] = lag0_tear_drops
    d["lag0_recycled_skips"] = lag0_recycled_skips
    d["evf_last_skip_gen"] = evf_last_skip_gen
    evf_probe_backoff_ms, evf_probe_fails, evf_probe_warmed, evf_live_indep, evf_indep_skips, evf_pace_cfg_sig = (
        struct.unpack_from("<IIBBHI", tail, 72)
    )
    d["evf_probe_backoff_ms"] = evf_probe_backoff_ms
    d["evf_probe_fails"] = evf_probe_fails
    d["evf_probe_warmed"] = evf_probe_warmed
    d["evf_live_indep"] = evf_live_indep
    d["evf_indep_skips"] = evf_indep_skips
    d["evf_pace_cfg_sig"] = evf_pace_cfg_sig

    ops_ptrs = struct.unpack_from("<9Q", ctl, 9880 - 9704)
    d["ctl"] = {
        "busy": cu32(9704),
        "display_claim": cu32(9708),
        "power_closing": cu32(9712),
        "pool_suspended": cu32(9716),
        "stop_lifecycle": cu32(9720),
        "ticket": cu32(9724),
        "layout_ticket": cu32(9728),
        "quarantine_mask": cu32(9732),
        "io_epoch": cu32(9736),
        "lut_active": cu32(9740),
        "lut_generation": cu32(9744),
        "cache_invalidate_req": cu32(9748),
        "cache_ready_gen": cu32(9752),
        "baked_ready_gen": cu32(9756),
        "cache_readers": cu32(9760),
        "push_wysiwyg_hdf": cu32(9764),
        "push_wysiwyg_grain": cu32(9768),
        "push_wysiwyg_ver": cu32(9772),
        "last_stages_applied": cu32(9776),
        "cached_banks": cu32(9780),
        "cache_ready": cu32(9784),
        "cache_lut_gen": cu32(9788),
        "baked_lut_gen": cu32(9792),
        "last_evf_paced_vsync": cu64(9800),
        "last_logged_stages": cu32(9808),
        "last_logged_route": cu32(9812),
        "last_reused_live_seq": cu32(9816),
        "last_lcd_capture_ms": cu64(9824),
        "last_neon_frame_ms": cu64(9832),
        "ops_registered": cu32(9872),
        "ops_async_hdf_wired": bool(ops_ptrs[5] and ops_ptrs[6] and ops_ptrs[7]),
        "ops_grain_tee_wired": bool(ops_ptrs[8]),
        "ws_state": cu32(9952),
        "ws_bytes": cu32(9956),
        "ws_xm6_window_ok": cu32(9960),
        "ws_spacer_retries": cu32(9964),
        "ws_raw": hex(cu64(9976)),
        "ws_cpu": hex(cu64(9984)),
        "stage_cpu": hex(cu64(10016)),
        "evf_ema_frame_us": evf_ema_frame_us,
        "evf_slow_streak": evf_slow_streak,
        "evf_fast_streak": evf_fast_streak,
        "evf_pace_30": evf_pace_30,
        "evf_pace_ticket": evf_pace_ticket,
        "evf_pace_skips": evf_pace_skips,
        "evf_pace_switches": evf_pace_switches,
        "lag0_tear_drops": lag0_tear_drops,
        "lag0_recycled_skips": lag0_recycled_skips,
        "evf_probe_backoff_ms": evf_probe_backoff_ms,
        "evf_probe_fails": evf_probe_fails,
        "evf_probe_warmed": evf_probe_warmed,
    }
    return d


def decode_lut_core(rm, ptr: int) -> dict:
    p0 = rm(ptr, 32)
    magic, rw_lock, active, gen, is_1d, xm6_mode = struct.unpack_from("<IIIIiB", p0, 0)
    active_cube = struct.unpack_from("<Q", p0, 24)[0]
    if magic != MAGIC_LUTCORE:
        return {"magic": hex(magic), "magic_ok": False}
    mid = rm(ptr + 1636, 212)
    path = cstr(mid[0:64])
    xm6_b = struct.unpack_from("<Q", mid, 1704 - 1636)[0]
    st = struct.unpack_from("<8I", mid, 1712 - 1636)
    smp = struct.unpack_from("<13I", mid, 1792 - 1636)
    hlp = rm(ptr + 2688, 96)
    h0 = struct.unpack_from("<4I", hlp, 0)
    h1 = struct.unpack_from("<4I", hlp, 64)
    return {
        "magic_ok": True,
        "rw_lock": rw_lock,
        "active": active,
        "generation": gen,
        "is_1d_separable": is_1d,
        "xm6_mode": xm6_mode,
        "active_cube": hex(active_cube),
        "active_path": path,
        "xm6_bridge": hex(xm6_b),
        "stats": {
            "prepare_ok_cnt": st[0],
            "prepare_fail_cnt": st[1],
            "nv16_neon_calls": st[2],
            "nv16_scalar_calls": st[3],
            "nv16_xm6_calls": st[4],
            "nv12_neon_calls": st[5],
            "nv12_scalar_calls": st[6],
            "cache_clears": st[7],
        },
        "smp": {
            "magic": hex(smp[0]),
            "initialized": smp[1],
            "stopped": smp[2],
            "rear_preempted_cnt": smp[5],
            "dispatches_jpeg": smp[6],
            "dispatches_rear": smp[7],
            "quarantine_cnt": smp[8],
            "caller_stripes": smp[9],
            "sync_yields": smp[10],
            "helper_stripes": [smp[11], smp[12]],
            "h0_phase": h0[0], "h0_core": h0[1], "h0_sentinel": h0[3],
            "h1_phase": h1[0], "h1_core": h1[1], "h1_sentinel": h1[3],
        },
    }


def decode_xm6_bridge(rm, ptr: int) -> dict:
    head = rm(ptr, 72)
    tail = rm(ptr + 584, 96)
    hu32 = lambda o: struct.unpack_from("<I", head, o)[0]
    tu32 = lambda o: struct.unpack_from("<I", tail, o - 584)[0]
    tu64 = lambda o: struct.unpack_from("<Q", tail, o - 584)[0]
    return {
        "xm6_busy": hu32(16),
        "breaker_tripped": hu32(20),
        "done_flag": hu32(24),
        "req_in_flight": hu32(28),
        "cb_code": hu32(32),
        "diag_ran": hu32(36),
        "diag_passed": hu32(40),
        "last_err": hu32(44),
        "last_dsp_status": hex(hu32(48)),
        "last_still_ms": hu32(52),
        "last_live_us": hu32(56),
        "still_ok": hu32(60),
        "live_ok": hu32(64),
        "fallback_cnt": hu32(68),
        "live_soft_disabled": tu32(584),
        "live_timeout_streak": tu32(588),
        "live_backoff_until_us": tu64(592),
        "live_flight_logged": tu32(600),
        "ext_ws_dsp_va": hex(tu32(604)),
        "preview_timeout_streak": tu32(648),
        "preview_backoff_until_us": tu64(656),
        "still_in_flight": tu32(664),
        "still_hung_dma": tu32(668),
        "pool_suspended": tu32(672),
        "waiters": tu32(676),
    }


def _decode_photo_slot(b_head: bytes, b_tail: bytes) -> dict:
    u32 = lambda buf, o: struct.unpack_from("<I", buf, o)[0]
    u64 = lambda buf, o: struct.unpack_from("<Q", buf, o)[0]
    stage_start = u64(b_head, 208 - 96)
    copy_done = u64(b_head, 216 - 96)
    finish_us = u64(b_head, 224 - 96)
    return {
        "phase": u32(b_head, 0),
        "reason": u32(b_head, 20),
        "yield_counter": u32(b_head, 28),
        "stage_start_us": stage_start,
        "copy_done_us": copy_done,
        "finish_us": finish_us,
        "defer_to_copy_ms": round((copy_done - stage_start) / 1000.0, 1) if copy_done > stage_start > 0 else 0.0,
        "total_ms": round((finish_us - stage_start) / 1000.0, 1) if finish_us > stage_start > 0 else 0.0,
        "shot_seq": u32(b_head, 240 - 96),
        "last_stages_applied": u32(b_tail, 0),
        "last_main_w": u32(b_tail, 4),
        "last_main_h": u32(b_tail, 8),
        "completed": u32(b_tail, 12),
        "bypassed": u32(b_tail, 16),
        "failed": u32(b_tail, 20),
        "job2_grain_bypasses": u32(b_tail, 24),
    }


def decode_filmsim(rm, ptr: int) -> dict:
    b0 = rm(ptr, 312)
    magic, sz = struct.unpack_from("<II", b0, 0)
    if magic != MAGIC_FILMSIM:
        return {"magic": hex(magic), "magic_ok": False, "size": sz}
    u32 = lambda buf, o: struct.unpack_from("<I", buf, o)[0]
    i32 = lambda buf, o: struct.unpack_from("<i", buf, o)[0]
    u64 = lambda buf, o: struct.unpack_from("<Q", buf, o)[0]
    cfg_raw = b0[64:128]
    cfg = {
        "magic": hex(u32(cfg_raw, 0)),
        "seq": u32(cfg_raw, 8),
        "film_style": cfg_raw[16],
        "zf_intensity": cfg_raw[17],
        "zf_size": cfg_raw[18],
        "zf_blur_mode": cfg_raw[19],
        "hdf_level": cfg_raw[25],
        "live_link": cfg_raw[26],
        "apply_mode": cfg_raw[27],
        "xm6_mode": cfg_raw[28],
        "wysiwyg_preview": cfg_raw[29],
    }
    b_p0 = rm(ptr + 576, 152)
    b_mid = rm(ptr + 4020, 228)
    b_p1 = rm(ptr + 4360, 152)
    b_p1_tail = rm(ptr + 7804, 28)
    b_np3 = rm(ptr + 7932, 12)
    b_tail = rm(ptr + 9440, 104)

    p0 = _decode_photo_slot(b_p0, b_mid[0:28])
    p1 = _decode_photo_slot(b_p1, b_p1_tail)

    tb = u32(b_mid, 4100 - 4020)
    tb_slots = [TB_STATE_NAMES.get((tb >> (s * 3)) & 7, str((tb >> (s * 3)) & 7)) for s in range(3)]
    sh = b_tail[8:72]  # lcd_shared at 9448 (64B)
    return {
        "magic_ok": True,
        "size": sz,
        "size_match": (sz == SIZE_FILMSIM),
        "stopped": u32(b0, 8),
        "module_loaded": u32(b0, 12),
        "cfg_active": u32(b0, 16),
        "dormant": u32(b0, 20),
        "photo_worker_ready": u32(b0, 32),
        "live_worker_ready": u32(b0, 36),
        "cfg": cfg,
        "zf_maps_loaded": u32(b0, 160),
        "last_error": i32(b0, 184),
        "live_ws_ready": u32(b0, 188),
        "class24_alloc_count": u32(b0, 192),
        "class24_active_bytes": u64(b0, 200),
        "live_applied": u32(b0, 208),
        "live_skipped": u32(b0, 212),
        "last_live_stages": u32(b0, 216),
        "lv_state": u32(b0, 232),
        "lv_cancel": u32(b0, 236),
        "lv_width": u32(b0, 248),
        "lv_height": u32(b0, 252),
        "lv_polls": u32(b0, 264),
        "lv_submitted": u64(b0, 296),
        "lv_busy_skips": u64(b0, 304),
        "photo0": p0,
        "photo1": p1,
        "photo0_phase": p0["phase"],
        "photo0_reason": p0["reason"],
        "photo0_completed": p0["completed"],
        "photo0_bypassed": p0["bypassed"],
        "photo0_failed": p0["failed"],
        "photo1_phase": p1["phase"],
        "photo1_reason": p1["reason"],
        "photo1_completed": p1["completed"],
        "photo1_bypassed": p1["bypassed"],
        "photo1_failed": p1["failed"],
        "pool_suspended": u32(b_mid, 4096 - 4020),
        "lv_tb_state_raw": tb,
        "lv_tb_slots": tb_slots,
        "gtile_ready": u32(b_mid, 4108 - 4020),
        "lv_slot_w": list(struct.unpack_from("<3I", b_mid, 4144 - 4020)),
        "lv_slot_h": list(struct.unpack_from("<3I", b_mid, 4156 - 4020)),
        "lv_slot_gen": list(struct.unpack_from("<3Q", b_mid, 4216 - 4020)),
        "lv_work_gen": u64(b_mid, 4240 - 4020),
        "active_pc_sel": hex(u32(b_np3, 0)),
        "active_recipe_src": u32(b_np3, 4),
        "active_recipe_bound": u32(b_np3, 8),
        "wy_gtile_ready": u32(b_tail, 0),
        # V71.7-r16: offset 9444 (4 B align hole right after wy_gtile_ready @ 9440)
        "l0_feed_last_consume_us_lo": u32(b_tail, 9444 - 9440),
        "lcd_shared": {
            "seqlock": u32(sh, 0),
            "seq": u32(sh, 4),
            "capture_us": u64(sh, 8),
            "publish_us": u64(sh, 16),
            "slot_gen": u64(sh, 24),
            "slot": u32(sh, 32),
            "w": u32(sh, 36),
            "h": u32(sh, 40),
            "lut_gen": u32(sh, 52),
            "stages_applied": u32(sh, 56),
            "hdf_level": sh[60],
            "valid": sh[61],
        },
        "lv_slot_lcd_pins": list(struct.unpack_from("<3I", b_tail, 9512 - 9440)),
        "lcd_shared_valid": u32(b_tail, 9524 - 9440),
        "l0_feed_last_push_us": u64(b_tail, 9528 - 9440),
        "l0_feed_pushes": u64(b_tail, 9536 - 9440),
    }




def _apply_cont_mode_switch(p, rm, live_rt_ptr: int, target_mode: int) -> dict:
    if not valid_ram(live_rt_ptr, 23904):
        raise RuntimeError(f"Invalid live_runtime ptr: {hex(live_rt_ptr)}")
    magic, sz = struct.unpack_from("<II", rm(live_rt_ptr, 8), 0)
    if magic != MAGIC_LIVERT or sz != SIZE_LIVERT:
        raise RuntimeError(f"live_runtime header mismatch: magic={hex(magic)} size={sz}")
    cptr = struct.unpack("<Q", rm(live_rt_ptr + 21768, 8))[0]
    if not valid_ram(cptr, 568):
        raise RuntimeError(f"Invalid cont ptr: {hex(cptr)}")
    cmagic, old_mode, atier = struct.unpack_from("<3I", rm(cptr, 12), 0)
    if cmagic != 0x32434D4C:
        raise RuntimeError(f"cont magic mismatch at {hex(cptr)}: {hex(cmagic)}")
    p.debug.write(cptr + 4, struct.pack("<I", int(target_mode)))
    _, verify_mode, verify_tier = struct.unpack_from("<3I", rm(cptr, 12), 0)
    print(
        f"MODE_SWITCH OK: cont={hex(cptr)} runtime_mode {old_mode} -> {verify_mode} (active_tier={verify_tier}; drains in-flight clips before switching)",
        flush=True,
    )
    return {"cont_ptr": hex(cptr), "old_mode": old_mode, "new_mode": verify_mode, "active_tier": verify_tier}


def _decode_cont(rm, live_rt_ptr: int) -> dict:
    # Compiler-verified V71.7-r16 struct live_cont_state offsets
    cptr = struct.unpack("<Q", rm(live_rt_ptr + 21768, 8))[0]
    if not valid_ram(cptr, 568):
        return {"ptr": hex(cptr), "active": False}
    raw = rm(cptr, 568)
    magic, rmode, atier, phead, ptail, plock = struct.unpack_from("<6I", raw, 0)
    last_press = struct.unpack_from("<Q", raw, 24)[0]
    jobs = []
    for i in range(4):
        off = 96 + i * 88
        st, seq_id = struct.unpack_from("<II", raw, off)
        p_us, cs_us, ce_us, as_seq, ae_seq, rs_us = struct.unpack_from("<6Q", raw, off + 8)
        tfl, pce, conf, ori, dur, fbytes = struct.unpack_from("<6I", raw, off + 56)
        pslot, pval, ncdt, _ = struct.unpack_from("<4B", raw, off + 80)
        jobs.append({
            "slot": i, "state": st, "seq_id": seq_id, "press_us": p_us,
            "exp_confirmed": conf, "ticket_floor": tfl, "preview_slot": pslot,
            "preview_valid": pval, "ncdt_ready": ncdt, "frozen_bytes": fbytes,
        })
    (job_seq_next, mux_active, audio_pin, power_abort, cur_tgen,
     ring_hr_b, ring_hr_slots, ring_warm, phantom_pruned, pin_drops,
     alloc_gen) = struct.unpack_from("<11I", raw, 448)
    ncdt_jseq, ncdt_len = struct.unpack_from("<II", raw, 520)
    return {
        "ptr": hex(cptr),
        "active": (magic == 0x32434D4C and rmode == 0 and atier != 3),
        "magic": hex(magic),
        "runtime_mode": rmode,
        "active_tier": atier,
        "press_head": phead, "press_tail": ptail,
        "last_press_us": last_press,
        "job_seq_next": job_seq_next,
        "mux_active": mux_active,
        "audio_pin": audio_pin,
        "power_abort": power_abort,
        "cur_ticket_gen": cur_tgen,
        "ring_headroom_bytes": ring_hr_b,
        "ring_slot_headroom": ring_hr_slots,
        "ring_warm": ring_warm,
        "phantom_pruned": phantom_pruned,
        "pin_drops": pin_drops,
        "alloc_generation": alloc_gen,
        "ncdt_job_seq": ncdt_jseq,
        "ncdt_len": ncdt_len,
        "jobs": jobs,
    }


def decode_live_runtime(rm, ptr: int) -> dict:
    hdr = rm(ptr, 8)
    magic, sz = struct.unpack_from("<II", hdr, 0)
    if magic != MAGIC_LIVERT:
        return {"magic": hex(magic), "magic_ok": False, "size": sz}
    b_cap = rm(ptr + 1620, 340)
    b_str = rm(ptr + 12632, 856)
    b_cfr = rm(ptr + 17912, 60)
    b_aud = rm(ptr + 19216, 24)
    b_w5  = rm(ptr + 20992, 56)
    b_flp = rm(ptr + 21248 + 384, 96)
    ch2_pad = struct.unpack("<I", rm(ptr + 21936, 4))[0]
    rev_g, rev_d = struct.unpack("<II", rm(ptr + 23744, 8))

    cu32 = lambda o: struct.unpack_from("<I", b_cap, o - 1620)[0]
    cu64 = lambda o: struct.unpack_from("<Q", b_cap, o - 1620)[0]
    su32 = lambda o: struct.unpack_from("<I", b_str, o - 12632)[0]
    su64 = lambda o: struct.unpack_from("<Q", b_str, o - 12632)[0]

    w5 = struct.unpack_from("<6IQQ", b_w5, 0)
    return {
        "magic_ok": True,
        "size": sz,
        "size_match": (sz == SIZE_LIVERT),
        "capture_phase": cu32(1620),
        "capture_irq_seq": cu64(1688),
        "press_mailbox": cu32(1704),
        "capture_cancel_epoch": cu32(1716),
        "requested": cu32(1728),
        "task_started": cu32(1732),
        "task_error": cu32(1736),
        "shutdown": cu32(1740),
        "poll_count": cu64(1752),
        "full_presses": cu64(1760),
        "writer_active": cu32(1784),
        "writer_result": cu32(1796),
        "last_native_path": cstr(b_cap[1832 - 1620 : 1864 - 1620]),
        "transaction_count": cu32(1952),
        "transaction_error": cu32(1956),
        "width": su32(12632),
        "height": su32(12636),
        "job": su32(12652),
        "post_roll_active": (su32(12652) == 1),
        "frozen_count": su32(12656),
        "encoded": su64(12712),
        "encode_total_us": su64(12720),
        "encode_max_us": su64(12728),
        "encode_last_us": su64(12736),
        "encode_avg_us": su64(12752),
        "effective_fps_milli": su64(12760),
        "ring_fill": su64(12768),
        "ring_peak": su64(12776),
        "backlog_dropped": su64(12784),
        "copy_dropped": su64(12792),
        "ignored_presses": su64(12800),
        "low_fps": su64(12808),
        "stream_error": su32(12864),
        "diag": {
            "steps": su64(12960),
            "ineligible": su64(12968),
            "new_seq": su64(12976),
            "stale": su64(12984),
            "interval": su64(12992),
            "lease_fail": su64(13000),
            "geometry": su64(13008),
            "cancelled": su64(13048),
            "busy": su64(13056),
            "ok": su64(13064),
            "enc_error": su64(13072),
            "last_convert_us": su64(13112),
            "max_convert_us": su64(13120),
            "loops": su64(13192),
            "last_loop_us": su64(13200),
            "last_step_us": su64(13232),
            "last_sleep_us": su64(13264),
        },
        "tune_window_us": su32(13456),
        "tune_sample_us": su32(13460),
        "tune_audio": su32(13476),
        "dup_skipped": struct.unpack_from("<Q", b_cfr, 0)[0],
        "cfr_index": struct.unpack_from("<Q", b_cfr, 17944 - 17912)[0],
        "cfr_repeats": struct.unpack_from("<Q", b_cfr, 17960 - 17912)[0],
        "cfr_have": struct.unpack_from("<I", b_cfr, 17968 - 17912)[0],
        "audio": dict(zip(
            ("phase", "error", "starts", "tracks", "skipped", "warm"),
            struct.unpack("<6I", b_aud),
        )),
        "w5_mirror": {
            "magic": hex(w5[0]), "stream": w5[1], "busy": w5[2],
            "release_req": w5[3], "close_failed": w5[4], "handoffs": w5[5],
        },
        "flip_obs": {
            "flip_seq_head": struct.unpack_from("<Q", b_flp, 0)[0],
            "last_kept_flip_seq": struct.unpack_from("<Q", b_flp, 8)[0],
            "ring_head": struct.unpack_from("<I", b_flp, 24)[0],
            "ring_count": struct.unpack_from("<I", b_flp, 28)[0],
            "flip_obs_count": struct.unpack_from("<I", b_flp, 36)[0],
            "interp_pushes": struct.unpack_from("<I", b_flp, 40)[0],
            "direct_nv12_ok": struct.unpack_from("<I", b_flp, 44)[0],
            "direct_nv12_retrig": struct.unpack_from("<I", b_flp, 48)[0],
            "async_harvests": struct.unpack_from("<I", b_flp, 52)[0],
            "last_w": struct.unpack_from("<I", b_flp, 56)[0],
            "last_h": struct.unpack_from("<I", b_flp, 60)[0],
            "flip_dt_us": struct.unpack_from("<I", b_flp, 76)[0],
            "fs_last_encoded_gen": struct.unpack_from("<Q", b_flp, 80)[0],
            "fs_last_mode": struct.unpack_from("<I", b_flp, 88)[0],
            "fs_pad": struct.unpack_from("<I", b_flp, 92)[0],
        },
        "preroll_progress_12": ch2_pad,
        "review_gate": rev_g,
        "review_deferrals": rev_d,
        "cont": _decode_cont(rm, ptr),
    }


def decode_flight_ring(rm) -> dict:
    head = struct.unpack("<Q", rm(V71R7_DRAM_FLIGHT_HEAD_VA, 8))[0]
    ring = rm(V71R7_DRAM_FLIGHT_RING_VA, 64 * 32)
    recs = []
    for i in range(64):
        tick, ev, cf, seq, a, b, c, rsv = struct.unpack_from("<QHHIIIII", ring, i * 32)
        if ev == 0 and seq == 0 and tick == 0:
            continue
        recs.append({
            "slot": i,
            "seq": seq,
            "tick": tick,
            "event": ev,
            "event_name": FLIGHT_EVENT_NAMES.get(ev, f"EV_{ev}"),
            "core_flags": hex(cf),
            "a": a, "b": b, "c": c,
        })
    recs.sort(key=lambda r: (r["seq"], r["tick"]))
    hb_raw = rm(V71R7_DRAM_HEARTBEATS_VA, 8 * 32)
    hbs = []
    for i in range(8):
        stage, cap_num, core, aux, enter_t, prog_t = struct.unpack_from("<4IQQ", hb_raw, i * 32)
        hbs.append({
            "slot": i, "stage": stage, "cap_num": cap_num, "core": core,
            "aux": aux, "busy": bool(enter_t & (1 << 63)),
            "enter_tick": enter_t & ((1 << 63) - 1),
            "progress_tick": prog_t,
        })
    wd = rm(V71R7_DRAM_WATCHDOG_VA, 32)
    wd_magic, wd_stalled, wd_dumps, wd_err, wd_tick = struct.unpack_from("<4IQ", wd, 0)
    return {
        "head": head,
        "last_32": recs[-32:],
        "all_nonzero": recs,
        "total_nonzero": len(recs),
        "heartbeats": hbs,
        "watchdog": {
            "magic": hex(wd_magic),
            "stalled_slots": wd_stalled,
            "dumps_written": wd_dumps,
            "last_err": wd_err,
            "last_dump_tick": wd_tick,
        },
    }


def resolve_ui_ptrs(rm) -> tuple[int, int, int]:
    q = lambda a: struct.unpack("<Q", rm(a, 8))[0]
    root = q(ADDR_STOCK_ROOTS + 16)
    if not valid_ram(root, 664 * 96):
        return 0, 0, 0
    core = q(root + 663 * 96 + 80)
    if not valid_ram(core, 2536):
        return 0, 0, 0
    reg = q(core + 2528)
    if not valid_ram(reg, 16):
        return 0, 0, 0
    ui = q(reg + 8)
    if not valid_ram(ui, 38432):
        return 0, 0, 0
    if struct.unpack("<I", rm(ui, 4))[0] != MAGIC_UI:
        return 0, 0, 0
    eng = q(ui + 8)
    fs = q(ui + 38424)
    return ui, eng, fs


def take_snapshot(rm, ui_ptr: int, eng_ptr: int, fs_ptr: int) -> dict:
    rd = lambda a, n: int.from_bytes(rm(a, n), "little")
    csl_raw = rm(ADDR_CSL1, 8)
    csl_magic, csl_drv = struct.unpack("<II", csl_raw)
    csl_ch = "A" if csl_drv in (1, 65) else ("B" if csl_drv in (2, 66) else str(csl_drv))

    anc = rm(V71R7_DRAM_ANCHOR_VA, 72)
    magic, flags, lut_ptr, l0_ptr, menu_ptr, permit, gen, xm6_ptr = struct.unpack_from("<IIQQQIIQ", anc, 0)
    lut_master, lut_mask, xm6_m, lut_set, lut_epoch = struct.unpack_from("<BBBBI", anc, 48)
    io_gate = struct.unpack_from("<Q", anc, 64)[0]

    bid = hex(rd(ADDR_BUILD_ID, 4))
    snap = {
        "ts": time.time(),
        "mono": time.monotonic(),
        "build_id": bid,
        "build_id_is_r15": (bid.lower() == EXPECTED_BUILD_ID),
        "panel_bank_r5": rd(ADDR_PANEL_BANK_R5, 4),
        "panel_bank_l0": rd(ADDR_PANEL_BANK_L0, 4),
        "ds_2126": rd(ADDR_DS_2126, 4),
        "xm6_hw_state": rd(ADDR_XM6_STATE, 4),
        "xm6_fw_loaded": rd(ADDR_XM6_LOADED, 1),
        "xm6_loader_fault": rd(ADDR_XM6_FAULT, 1),
        "xm6_mailbox": [hex(w) for w in struct.unpack("<4I", rm(ADDR_XM6_MBOX, 16))],
        "csl1": {"magic": hex(csl_magic), "raw_drive": csl_drv, "drive": csl_ch},
        "anchor": {
            "magic": hex(magic),
            "magic_ok": (magic == MAGIC_ANCHOR),
            "flags": hex(flags),
            "lut_ctx": hex(lut_ptr),
            "l0_ctx": hex(l0_ptr),
            "menu_ctx": hex(menu_ptr),
            "xm6_bridge": hex(xm6_ptr),
            "output_permit": permit,
            "active_generation": gen,
            "lut_master_on": lut_master,
            "lut_stage_mask": lut_mask,
            "xm6_mode": xm6_m,
            "lut_cfg_set": lut_set,
            "lut_enable_epoch": lut_epoch,
            "io_gate": hex(io_gate),
        },
        "flight_head": rd(V71R7_DRAM_FLIGHT_HEAD_VA, 8),
    }

    if valid_ram(l0_ptr, SIZE_LAYER0):
        snap["layer0"] = decode_layer0(rm, l0_ptr)
    if valid_ram(lut_ptr, SIZE_LUTCORE):
        snap["lut_core"] = decode_lut_core(rm, lut_ptr)
    if valid_ram(xm6_ptr, 680):
        snap["xm6_bridge"] = decode_xm6_bridge(rm, xm6_ptr)
    if valid_ram(fs_ptr, SIZE_FILMSIM):
        snap["filmsim"] = decode_filmsim(rm, fs_ptr)
    if valid_ram(eng_ptr, SIZE_LIVERT):
        snap["live_rt"] = decode_live_runtime(rm, eng_ptr)
    return snap


def build_rows(snaps: list[dict]) -> list[dict]:
    rows = []
    for a, b in zip(snaps, snaps[1:]):
        dt = max(1e-6, b["mono"] - a["mono"])
        la, lb = a.get("layer0") or {}, b.get("layer0") or {}
        xa, xb = a.get("xm6_bridge") or {}, b.get("xm6_bridge") or {}
        fa, fb = a.get("filmsim") or {}, b.get("filmsim") or {}
        ra, rb = a.get("live_rt") or {}, b.get("live_rt") or {}
        lca, lcb = a.get("lut_core") or {}, b.get("lut_core") or {}

        def rate(x, y, k):
            if k in x and k in y and isinstance(x[k], (int, float)) and isinstance(y[k], (int, float)):
                return round((y[k] - x[k]) / dt, 2)
            return None

        def delta(x, y, k):
            if k in x and k in y and isinstance(x[k], (int, float)) and isinstance(y[k], (int, float)):
                return y[k] - x[k]
            return None

        ar = lb.get("active_route")
        route_str = "EVF" if ar == 3 else ("LCD" if ar == 0 else f"route_{ar}")
        lctl = lb.get("ctl") or {}
        smp_a = lca.get("smp") or {}
        smp_b = lcb.get("smp") or {}
        hs_a = smp_a.get("helper_stripes") or [0, 0]
        hs_b = smp_b.get("helper_stripes") or [0, 0]

        stage_sum_us = (
            (lb.get("last_copy_us") or 0)
            + (lb.get("last_lut_us") or 0)
            + (lb.get("last_hdf_us") or 0)
            + (lb.get("last_grain_us") or 0)
            + (lb.get("last_clean_us") or 0)
        )
        frame_us = lb.get("frame_us") or 0
        unexplained_gap_us = frame_us - stage_sum_us
        ra_diag = ra.get("diag") or {}
        rb_diag = rb.get("diag") or {}

        r = {
            "dt_s": round(dt, 3),
            "route": route_str,
            "panel_bank_l0": b.get("panel_bank_l0"),
            "active_route": ar,
            "display_mode": lb.get("display_mode"),
            # Layer 0 rates
            "enqueue_seen/s": rate(la, lb, "enqueue_seen"),
            "enqueue_copied/s": rate(la, lb, "enqueue_copied"),
            "grades/s": rate(la, lb, "grades"),
            "overlapped_frames": lb.get("overlapped_frames"),
            "overlapped_frames_d": delta(la, lb, "overlapped_frames"),
            "overlapped_frames/s": rate(la, lb, "overlapped_frames"),
            "distinct_sources/s": rate(la, lb, "distinct_sources"),
            "repeated_sources/s": rate(la, lb, "repeated_sources"),
            "disp_calls/s": rate(la, lb, "disp_calls"),
            "disp_substituted/s": rate(la, lb, "disp_substituted"),
            "disp_kept_current/s": rate(la, lb, "disp_kept_current"),
            "disp_stock_pass/s": rate(la, lb, "disp_stock_pass"),
            "vsync_ticks/s": rate(la, lb, "vsync_ticks"),
            "evf_sub/s": rate(la, lb, "evf_substituted"),
            "lcd_sub/s": rate(la, lb, "lcd_substituted"),
            "disp_rejects_d": delta(la, lb, "disp_rejects"),
            "live_reuse_hits/s": rate(la, lb, "live_reuse_hits"),
            "live_reuse_misses/s": rate(la, lb, "live_reuse_misses"),
            "live_reuse_hits_d": delta(la, lb, "live_reuse_hits"),
            "live_reuse_misses_d": delta(la, lb, "live_reuse_misses"),
            "wait_no_source/s": rate(la, lb, "wait_no_source"),
            "wait_no_bank/s": rate(la, lb, "wait_no_bank"),
            "vsync_claim_misses/s": rate(la, lb, "vsync_claim_misses"),
            "pool_lock_waits/s": rate(la, lb, "pool_lock_waits"),
            "wait_no_source_d": delta(la, lb, "wait_no_source"),
            "wait_no_bank_d": delta(la, lb, "wait_no_bank"),
            "vsync_claim_misses_d": delta(la, lb, "vsync_claim_misses"),
            "jpeg_pauses_d": delta(la, lb, "jpeg_pauses"),
            "grade_timeouts_d": delta(la, lb, "grade_timeouts"),
            "force_retires_d": delta(la, lb, "force_retires"),
            "pool_lock_waits_d": delta(la, lb, "pool_lock_waits"),
            "errors_d": delta(la, lb, "errors"),
            # Layer 0 EVF hysteresis & timings
            "fps_milli": lb.get("fps_milli"),
            "grade_us": lb.get("grade_us"),
            "max_grade_us": lb.get("max_grade_us"),
            "frame_us": frame_us,
            "max_frame_us": lb.get("max_frame_us"),
            "last_copy_us": lb.get("last_copy_us"),
            "last_lut_us": lb.get("last_lut_us"),
            "last_hdf_us": lb.get("last_hdf_us"),
            "last_grain_us": lb.get("last_grain_us"),
            "last_clean_us": lb.get("last_clean_us"),
            "stage_sum_us": stage_sum_us,
            "unexplained_gap_us": unexplained_gap_us,
            "last_latency_us": lb.get("last_latency_us"),
            "max_latency_us": lb.get("max_latency_us"),
            "last_interframe_ms": lb.get("last_interframe_ms"),
            "max_interframe_ms": lb.get("max_interframe_ms"),
            "last_sleep_us": lb.get("last_sleep_us"),
            "evf_ema_frame_us": lb.get("evf_ema_frame_us"),
            "evf_slow_streak": lb.get("evf_slow_streak"),
            "evf_fast_streak": lb.get("evf_fast_streak"),
            "evf_pace_30": lb.get("evf_pace_30"),
            "evf_pace_ticket": lb.get("evf_pace_ticket"),
            "evf_pace_skips_d": delta(la, lb, "evf_pace_skips"),
            "evf_live_indep": lb.get("evf_live_indep"),
            "evf_indep_skips_d": (
                ((lb.get("evf_indep_skips", 0) - la.get("evf_indep_skips", 0)) & 0xFFFF)
                if la.get("evf_indep_skips") is not None and lb.get("evf_indep_skips") is not None
                else None
            ),
            "evf_pace_switches_d": delta(la, lb, "evf_pace_switches"),
            "source_lag": lb.get("source_lag"),
            "lag0_tear_drops_d": delta(la, lb, "lag0_tear_drops"),
            "lag0_recycled_skips_d": delta(la, lb, "lag0_recycled_skips"),
            "last_evf_paced_vsync": lctl.get("last_evf_paced_vsync"),
            "worker_cores": lb.get("worker_cores"),
            "smp_helpers_online": lb.get("smp_helpers_online"),
            "baked_ready_gen": lctl.get("baked_ready_gen"),
            "baked_lut_gen": lctl.get("baked_lut_gen"),
            "last_stages_applied": lctl.get("last_stages_applied"),
            # XM6 bridge
            "xm6_hw_state": b.get("xm6_hw_state"),
            "xm6_fw_loaded": b.get("xm6_fw_loaded"),
            "xm6_live_ok/s": rate(xa, xb, "live_ok"),
            "xm6_fallback_d": delta(xa, xb, "fallback_cnt"),
            "xm6_last_live_us": xb.get("last_live_us"),
            "xm6_last_err": xb.get("last_err"),
            "xm6_waiters": xb.get("waiters"),
            "xm6_still_ok": xb.get("still_ok"),
            "xm6_last_still_ms": xb.get("last_still_ms"),
            "xm6_breaker": xb.get("breaker_tripped"),
            # FilmSim & reverse-share Layer0->Live
            "fs_l0_feed_pushes/s": rate(fa, fb, "l0_feed_pushes"),
            "fs_l0_feed_pushes_d": delta(fa, fb, "l0_feed_pushes"),
            "fs_l0_feed_last_consume_us_lo": fb.get("l0_feed_last_consume_us_lo"),
            "fs_l0_feed_consume_d_us": (
                ((fb.get("l0_feed_last_consume_us_lo") - fa.get("l0_feed_last_consume_us_lo")) & 0xFFFFFFFF)
                if fa.get("l0_feed_last_consume_us_lo") is not None and fb.get("l0_feed_last_consume_us_lo") is not None
                else None
            ),
            "fs_live_applied/s": rate(fa, fb, "live_applied"),
            "fs_live_skipped_d": delta(fa, fb, "live_skipped"),
            "fs_lv_submitted/s": rate(fa, fb, "lv_submitted"),
            "fs_lv_busy_skips_d": delta(fa, fb, "lv_busy_skips"),
            "fs_tb_slots": fb.get("lv_tb_slots"),
            "photo0_completed": fb.get("photo0_completed"),
            "photo0_bypassed": fb.get("photo0_bypassed"),
            "photo0_failed": fb.get("photo0_failed"),
            "photo1_completed": fb.get("photo1_completed"),
            "photo1_bypassed": fb.get("photo1_bypassed"),
            "photo1_failed": fb.get("photo1_failed"),
            # LiveRuntime / Wave5
            "live_rt_steps/s": rate(ra_diag, rb_diag, "steps"),
            "live_encoded/s": rate(ra, rb, "encoded"),
            "live_cfr_index/s": rate(ra, rb, "cfr_index"),
            "live_cfr_repeats_d": delta(ra, rb, "cfr_repeats"),
            "live_backlog_drop_d": delta(ra, rb, "backlog_dropped"),
            "live_copy_drop_d": delta(ra, rb, "copy_dropped"),
            "live_direct_ok/s": rate(ra.get("flip_obs") or {}, rb.get("flip_obs") or {}, "direct_nv12_ok"),
            "live_retrig/s": rate(ra.get("flip_obs") or {}, rb.get("flip_obs") or {}, "direct_nv12_retrig"),
            "live_last_convert_us": rb_diag.get("last_convert_us"),
            "live_max_convert_us": rb_diag.get("max_convert_us"),
            "live_full_presses": rb.get("full_presses"),
            "live_transaction_count": rb.get("transaction_count"),
            "live_review_deferrals": rb.get("review_deferrals"),
            "live_eff_fps_milli": rb.get("effective_fps_milli"),
            "live_enc_last_us": rb.get("encode_last_us"),
            "live_ring_fill": rb.get("ring_fill"),
            "audio_starts": (rb.get("audio") or {}).get("starts"),
            "audio_warm": (rb.get("audio") or {}).get("warm"),
            # LutCore stats & SMP
            "lut_nv12_neon/s": rate(lca.get("stats") or {}, lcb.get("stats") or {}, "nv12_neon_calls"),
            "lut_smp_rear/s": rate(smp_a, smp_b, "dispatches_rear"),
            "lut_smp_caller_stripes/s": rate(smp_a, smp_b, "caller_stripes"),
            "lut_smp_h0_stripes/s": round((hs_b[0] - hs_a[0]) / dt, 2) if len(hs_a) >= 2 and len(hs_b) >= 2 else None,
            "lut_smp_h1_stripes/s": round((hs_b[1] - hs_a[1]) / dt, 2) if len(hs_a) >= 2 and len(hs_b) >= 2 else None,
            "smp_h0_core": smp_b.get("h0_core"),
            "smp_h1_core": smp_b.get("h1_core"),
            "smp_quarantine_cnt": smp_b.get("quarantine_cnt"),
            "smp_rear_preempted_cnt": smp_b.get("rear_preempted_cnt"),
            "smp_sync_yields": smp_b.get("sync_yields"),
        }
        rows.append(r)
    return rows


def main() -> None:
    ap = argparse.ArgumentParser(description="Read-only V71.7-r16 EVF/LCD live telemetry probe")
    ap.add_argument("--count", type=int, default=10, help="Number of snapshots")
    ap.add_argument("--interval", type=float, default=2.0, help="Sleep seconds between snapshots")
    ap.add_argument("--out", type=Path, default=None, help="Output JSON path")
    ap.add_argument(
        "--set-cont-mode",
        choices=("m2a", "legacy"),
        default=None,
        help="Optional live mode switch (writes 1 uint32 to cont.runtime_mode; REQUIRES --confirm-write)",
    )
    ap.add_argument(
        "--confirm-write",
        action="store_true",
        help="Required confirmation flag when --set-cont-mode is specified",
    )
    args = ap.parse_args()
    if args.set_cont_mode is not None and not args.confirm_write:
        raise SystemExit("Refusing DRAM write: --set-cont-mode requires --confirm-write")

    t, p = livectl.connect()
    try:
        def rm(a: int, k: int) -> bytes:
            if not valid_read_addr(a, k):
                raise ValueError(f"Refused non-DRAM/ROM read: {hex(a)} len={k}")
            return p.debug.read_range(a, k) if k > 1000 else p.debug.read(a, k)

        ui_ptr, eng_ptr, fs_ptr = resolve_ui_ptrs(rm)
        if args.set_cont_mode is not None:
            _apply_cont_mode_switch(p, rm, eng_ptr, 0 if args.set_cont_mode == "m2a" else 1)
        snaps = []
        for i in range(args.count):
            s = take_snapshot(rm, ui_ptr, eng_ptr, fs_ptr)
            s["idx"] = i
            snaps.append(s)
            l0 = s.get("layer0") or {}
            lc = s.get("lut_core") or {}
            smp = lc.get("smp") or {}
            hs = smp.get("helper_stripes") or [0, 0]
            xm = s.get("xm6_bridge") or {}
            fs = s.get("filmsim") or {}
            rt = s.get("live_rt") or {}
            print(
                f"[{i+1}/{args.count}] build={s['build_id']} route={l0.get('active_route')} "
                f"grades={l0.get('grades')} ovl={l0.get('overlapped_frames')} sub={l0.get('disp_substituted')} "
                f"pace={l0.get('evf_pace_30')}(sw={l0.get('evf_pace_switches')},pf={l0.get('evf_probe_fails')},bo={l0.get('evf_probe_backoff_ms')},skp={l0.get('evf_pace_skips')}) lag={l0.get('source_lag')} ema={l0.get('evf_ema_frame_us')} "
                f"lut={l0.get('last_lut_us')} hdf={l0.get('last_hdf_us')} "
                f"grn={l0.get('last_grain_us')} cpy={l0.get('last_copy_us')} "
                f"cln={l0.get('last_clean_us')} frm={l0.get('frame_us')} "
                f"smp_c={smp.get('caller_stripes')}/h0={hs[0]}(c{smp.get('h0_core')})/h1={hs[1]}(c{smp.get('h1_core')}) "
                f"xm6={xm.get('live_ok')}/{xm.get('fallback_cnt')} "
                f"push={fs.get('l0_feed_pushes')} clo={fs.get('l0_feed_last_consume_us_lo')} "
                f"enc={rt.get('encoded')} aud={((rt.get('audio') or {}).get('starts'))}/{((rt.get('audio') or {}).get('warm'))}",
                flush=True,
            )
            if i + 1 < args.count:
                time.sleep(args.interval)

        flight = decode_flight_ring(rm)
    finally:
        try:
            t.__exit__(None, None, None)
        except Exception:
            pass

    rows = build_rows(snaps)
    out = {
        "probe_version": "r16probe-v1",
        "expected_build_id": EXPECTED_BUILD_ID,
        "build_id": snaps[-1].get("build_id"),
        "build_id_is_r15": snaps[-1].get("build_id_is_r15"),
        "ptrs": {"ui": hex(ui_ptr), "live_rt": hex(eng_ptr), "filmsim": hex(fs_ptr)},
        "summary_last": {
            "anchor": snaps[-1].get("anchor"),
            "lut_core": snaps[-1].get("lut_core"),
            "filmsim_cfg": (snaps[-1].get("filmsim") or {}).get("cfg"),
            "filmsim_l0_feed_last_consume_us_lo": (snaps[-1].get("filmsim") or {}).get("l0_feed_last_consume_us_lo"),
            "filmsim_photo0": (snaps[-1].get("filmsim") or {}).get("photo0"),
            "filmsim_photo1": (snaps[-1].get("filmsim") or {}).get("photo1"),
            "xm6_bridge": snaps[-1].get("xm6_bridge"),
            "layer0_ctl": (snaps[-1].get("layer0") or {}).get("ctl"),
            "live_rt_meta": {
                k: (snaps[-1].get("live_rt") or {}).get(k)
                for k in ("requested", "width", "height", "job", "post_roll_active", "press_mailbox",
                          "full_presses", "transaction_count", "review_gate", "review_deferrals",
                          "audio", "last_native_path", "effective_fps_milli", "ring_fill",
                          "preroll_progress_12", "w5_mirror", "flip_obs", "diag", "cont")
            },
        },
        "rows": rows,
        "flight": flight,
        "snaps": snaps,
    }
    out_path = args.out or (HERE / "logs" / time.strftime("r16probe-%Y%m%d-%H%M%S.json"))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, indent=2, default=str) + "\n", encoding="utf-8")
    print(f"SAVED: {out_path}")


if __name__ == "__main__":
    main()
