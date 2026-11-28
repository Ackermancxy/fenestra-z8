#!/usr/bin/env python3
"""V71.7-r17 Real-Binary ARM64 Unicorn Verification Suite.

Executes ACTUAL compiled AArch64 instructions directly from final/main.main
(verified byte-for-byte against build/pb.elf and final/payload.elf, with strict
x19..x29 and sp callee-saved ABI verification on every call) across ALL 4 groups:

  (A) r16 regression checks:
      - pb_output_initialize_global (0x4019aff0 via 0x401a38c8) + pb_output_valid (0x4019af04)
      - filmsim_wysiwyg_is_still_capturing (single-slot 0, double-slot 1, Z8_NFSP_POOL 1)
      - ticket_lock TTAS + live_closed_notify + 1.5 s closed-ticket fallback

  (B) Issue #1 Real-Binary Standby/Wake & C64/PB checks:
      - v71r7_power_sync_hook_c(10, 3): invokes live_runtime_power_off_sync ->
        filmsim_runtime_pool_suspend -> v71r7_layer0_power_off_sync BEFORE stock 0x40d60e94
      - live_runtime_power_off_sync(): sets r->standby_pause=1, u->standby_pause=1,
        cs->power_abort=1, flag_req=1, waits until audio_z8==LAZ8_IDLE & 0xa02d4cb48<=1 & quiet
      - live_ui_system_dispatch: ev=7 (power_off_sync + C64 save + 0x401a6908 + standby_kept + 0x401d6000),
        ev=8 (zero-I/O no-op, keeps standby_pause==1), ev=14 (no 0x401a6908),
        ev=15 (live_runtime_standby_resume + async flag_req=3 + C64 PC >=0x1000 restore via 0x403f96a8)
      - flag_step: >10 s timer does 0 Card I/O when usb==0 OR standby_pause==1; restores when usb==1 && !standby_pause
      - pb_system_notify (Stage 0 pb.elf): ev=7 sets standby_pause=1, ev=8 keeps 1, ev=15 clears 0

  (C) Issue #2 Real-Binary Pool-Switch / NV16-Cancel / Quarantine checks:
      - z8_nfsp_class24_busy: QUARANTINE+blocks -> 2, QUARANTINE+0blocks -> 0, PROCESS/READY -> 1
      - z8_nfsp_cancel_pool + z8_nfsp_reclaim_cancelled + z8_nfsp_engine_begin_ex:
        committed READY reclaims immediately on cancel==2; Jobs 2..6 rejected on cancel==2;
        QUARANTINE freed iff can_free_quar==1 and !active_engines
      - v71r7_lut_apply_still_nv16_oop & v71r7_lut_apply_still_nv16: -1 on POOL_SUSPENDED, -2 on undrained SMP
      - v71r7_layer0_pool_suspend: tri-state 0 (drained) / 1 (busy) / 2 (quarantined)
      - filmsim_runtime_pool_suspend: 0 when drained, exact residual bitmask when held/quarantined

  (D) Issue #3 Real-Binary Live Ticket & Shared Ready-Predicate checks:
      - legacy_missing_CLOSE: waits @ 14.999999 s, times out @ >15 s -> job=4, open=0, LIVE_BUSY=0, log=0x544f
      - legacy_closed_zero_size: waits @ 3.999999 s, times out @ >4 s -> job=4, open=0, LIVE_BUSY=0, log=0x544f
      - cont_missing_CLOSE_no_domino_kill: Job 1 >12 s timeout clears Ticket 1 open=0; Job 2 immediately accepts Ticket 2
      - cont_late_close_11_5s_grace_not_killed: closed @ 11.5 s survives 12.1 s, accepted @ 13.0 s
      - live_status_matches_admission: all 8 non-ready conditions match live_press_notify_cont / live_press_notify 1-to-1
"""
from __future__ import annotations

import hashlib
import io
import json
import struct
import subprocess
import tempfile
from pathlib import Path

from elftools.elf.elffile import ELFFile
from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM, UC_HOOK_CODE, UC_HOOK_MEM_INVALID
from unicorn.arm64_const import *

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "tests/verify_arm/r17_fixes_arm.json"
BASE = 0x40160000

MAIN = (ROOT / "final/main.main").read_bytes()
MAIN_SHA = hashlib.sha256(MAIN).hexdigest()
MANIFEST = json.loads((ROOT / "final/v71-manifest.json").read_text())
assert MAIN_SHA == MANIFEST["stages"]["stage3_font_cjk_zhui"]["sha256"], "main.main SHA vs manifest mismatch"

PAYLOAD_BYTES = (ROOT / "final/payload.elf").read_bytes()
PAYLOAD_SHA = hashlib.sha256(PAYLOAD_BYTES).hexdigest()
PAYLOAD_ELF = ELFFile(io.BytesIO(PAYLOAD_BYTES))

PB_BYTES = (ROOT / "build/pb.elf").read_bytes()
PB_SHA = hashlib.sha256(PB_BYTES).hexdigest()
PB_ELF = ELFFile(io.BytesIO(PB_BYTES))


def load_syms(elf: ELFFile) -> tuple[dict[str, int], dict[str, object], dict[str, list[int]]]:
    syms: dict[str, int] = {}
    info: dict[str, object] = {}
    all_addrs: dict[str, list[int]] = {}
    st = elf.get_section_by_name(".symtab")
    for s in st.iter_symbols():
        if s.name and (isinstance(s["st_shndx"], int) or s["st_shndx"] == "SHN_ABS"):
            all_addrs.setdefault(s.name, []).append(s["st_value"])
            if s.name not in syms or s["st_info"]["bind"] == "STB_GLOBAL":
                syms[s.name] = s["st_value"]
                info[s.name] = s
    return syms, info, all_addrs


P_SYMS, P_INFO, P_ALL = load_syms(PAYLOAD_ELF)
PB_SYMS, PB_INFO, PB_ALL = load_syms(PB_ELF)


def verify_elf_matches_main(elf: ELFFile, info: dict, names: list[str]) -> None:
    for name in names:
        s = info[name]
        sec = elf.get_section(s["st_shndx"])
        off = s["st_value"] - sec["sh_addr"]
        body = sec.data()[off : off + s["st_size"]]
        at = s["st_value"] - BASE
        assert MAIN[at : at + len(body)] == body, f"ELF/MAIN mismatch on {name} @ {s['st_value']:#x}"


def decode_b(va: int) -> int:
    w = struct.unpack_from("<I", MAIN, va - BASE)[0]
    assert (w >> 26) == 5, f"Expected B at {va:#x}, got {w:#x}"
    imm = ((w & 0x3FFFFFF) ^ 0x2000000) - 0x2000000
    return va + imm * 4


def query_c_offsets(src_includes: list[Path], header_code: str, exprs: list[str]) -> dict[str, int]:
    with tempfile.TemporaryDirectory(prefix="v71-r17-abi-") as td:
        cf = Path(td) / "abi.c"
        of = Path(td) / "abi.o"
        cf.write_text(
            "#include <stddef.h>\n#include <stdint.h>\n"
            + header_code
            + "\nconst unsigned long vals[] = {"
            + ",".join(exprs)
            + "};\n"
        )
        cmd = [
            "/usr/bin/clang", "--target=aarch64-none-elf", "-Os", "-ffreestanding", "-fno-builtin",
            "-mgeneral-regs-only", "-mstrict-align",
        ]
        for inc in src_includes:
            cmd.append(f"-I{inc}")
        cmd += ["-c", str(cf), "-o", str(of)]
        subprocess.run(cmd, check=True)
        ef = ELFFile(io.BytesIO(of.read_bytes()))
        sym = ef.get_section_by_name(".symtab").get_symbol_by_name("vals")[0]
        raw = ef.get_section(sym["st_shndx"]).data()[sym["st_value"] :][: 8 * len(exprs)]
        return dict(zip(exprs, struct.unpack("<" + "Q" * len(exprs), raw)))


def query_all_offsets() -> tuple[dict[str, int], dict[str, int], dict[str, int], dict[str, int], dict[str, int]]:
    src_fix37 = ROOT / "work/src-fix37"
    pb_src = ROOT / "work/pb-fix37"
    pb_inc = pb_src / "core-include"
    fs_root = ROOT / "work/filmsim"
    lut_core = ROOT / "work/lut_core"
    lut_prev = ROOT / "work/lut_preview"

    # 1. live_runtime + live_cont_state + UiState + CorePrefix
    ui_c = (src_fix37 / "ui/live_ui.c").read_text()
    cp_s = ui_c.index("typedef struct {\n    FxNativeDescriptor setup;")
    cp_e = ui_c.index("} CorePrefix;", cp_s) + len("} CorePrefix;")
    ui_s = ui_c.index("typedef struct {\n    uint32_t magic;")
    ui_e = ui_c.index("} UiState;", ui_s) + len("} UiState;")
    ui_hdr = (
        '#include "runtime.h"\n'
        '#include "fenestra_native_menu.h"\n'
        '#include "fenestra_native_display.h"\n'
        '#include "fenestra_demo.h"\n'
        '#include "fenestra_scene.h"\n'
        '#include "ui/icon32_shoot.h"\n'
        '#include "ui/evf_diag.h"\n'
        + ui_c[cp_s:cp_e] + "\n"
        + ui_c[ui_s:ui_e] + "\n"
    )
    rt_exprs = [
        "sizeof(struct live_runtime)",
        "offsetof(struct live_runtime, magic)",
        "offsetof(struct live_runtime, size)",
        "offsetof(struct live_runtime, requested)",
        "offsetof(struct live_runtime, task_started)",
        "offsetof(struct live_runtime, shutdown)",
        "offsetof(struct live_runtime, capture.phase)",
        "offsetof(struct live_runtime, capture.requested)",
        "offsetof(struct live_runtime, capture.press_us)",
        "offsetof(struct live_runtime, capture.press_mailbox)",
        "offsetof(struct live_runtime, card_epoch)",
        "offsetof(struct live_runtime, ticket_lock)",
        "offsetof(struct live_runtime, ticket_generation)",
        "offsetof(struct live_runtime, press_ticket_floor)",
        "offsetof(struct live_runtime, ticket_drops)",
        "offsetof(struct live_runtime, tickets)",
        "offsetof(struct live_runtime, stream.job)",
        "offsetof(struct live_runtime, stream.clip_end)",
        "offsetof(struct live_runtime, stream.ignored_presses)",
        "offsetof(struct live_runtime, stream.encoder.hw)",
        "offsetof(struct live_runtime, audio.active)",
        "offsetof(struct live_runtime, audio.descriptor)",
        "offsetof(struct live_runtime, audio_z8.phase)",
        "offsetof(struct live_runtime, audio_phase)",
        "offsetof(struct live_runtime, audio_warm)",
        "offsetof(struct live_runtime, audio_error)",
        "offsetof(struct live_runtime, crumb_pad)",
        "offsetof(struct live_runtime, cont)",
        "offsetof(struct live_runtime, standby_pause)",
        "offsetof(struct live_runtime, ch2_pad)",
        "offsetof(struct live_runtime, review_gate)",
        "offsetof(struct live_runtime, flag_req)",
        "offsetof(struct live_runtime, flag_n)",
        "offsetof(struct live_runtime, flag_t)",
        "offsetof(struct live_runtime, flag_buf)",
        "offsetof(struct live_runtime, flag_parks)",
        "offsetof(struct live_runtime, flag_restores)",
        "offsetof(struct live_runtime, flag_err)",
        "offsetof(struct live_runtime, task_error)",
        "sizeof(struct live_cont_state)",
        "offsetof(struct live_cont_state, magic)",
        "offsetof(struct live_cont_state, runtime_mode)",
        "offsetof(struct live_cont_state, active_tier)",
        "offsetof(struct live_cont_state, press_head)",
        "offsetof(struct live_cont_state, press_tail)",
        "offsetof(struct live_cont_state, jobs)",
        "offsetof(struct live_cont_state, mux_active)",
        "offsetof(struct live_cont_state, power_abort)",
        "offsetof(struct live_cont_state, ring_headroom_bytes)",
        "offsetof(struct live_cont_state, ring_slot_headroom)",
        "offsetof(struct live_cont_state, ring_warm)",
        "offsetof(struct live_cont_state, ext_tickets)",
        "sizeof(struct live_cap_job)",
        "offsetof(struct live_cap_job, state)",
        "offsetof(struct live_cap_job, seq_id)",
        "offsetof(struct live_cap_job, press_us)",
        "offsetof(struct live_cap_job, au_start_seq)",
        "offsetof(struct live_cap_job, au_end_seq)",
        "offsetof(struct live_cap_job, ready_since_us)",
        "offsetof(struct live_cap_job, ticket_floor)",
        "offsetof(struct live_cap_job, exp_confirmed)",
        "sizeof(struct live_ticket)",
        "offsetof(struct live_ticket, descriptor)",
        "offsetof(struct live_ticket, generation)",
        "offsetof(struct live_ticket, size)",
        "offsetof(struct live_ticket, success_us)",
        "offsetof(struct live_ticket, fd)",
        "offsetof(struct live_ticket, file_id)",
        "offsetof(struct live_ticket, card_epoch)",
        "offsetof(struct live_ticket, open)",
        "offsetof(struct live_ticket, success)",
        "offsetof(struct live_ticket, closed)",
        "offsetof(struct live_ticket, path)",
        "sizeof(UiState)",
        "offsetof(UiState, magic)",
        "offsetof(UiState, engine)",
        "offsetof(UiState, shutdown)",
        "offsetof(UiState, usb)",
        "offsetof(UiState, standby_kept)",
        "offsetof(UiState, filmsim_context)",
        "offsetof(UiState, standby_pause)",
        "offsetof(UiState, c64_saved_photo_pc)",
        "offsetof(UiState, c64_saved_video_pc)",
        "sizeof(CorePrefix)",
        "offsetof(CorePrefix, setup.count)",
        "offsetof(CorePrefix, magic)",
        "offsetof(CorePrefix, installed)",
        "offsetof(CorePrefix, phase)",
        "offsetof(CorePrefix, events)",
    ]
    rt_o = query_c_offsets([src_fix37, src_fix37 / "codec/freestanding", pb_inc], ui_hdr, rt_exprs)

    # 2. PbRuntime
    pb_exprs = [
        "sizeof(PbRuntime)",
        "offsetof(PbRuntime, magic)",
        "offsetof(PbRuntime, bytes)",
        "offsetof(PbRuntime, shutdown)",
        "offsetof(PbRuntime, key_epoch)",
        "offsetof(PbRuntime, cache_valid)",
        "offsetof(PbRuntime, neg_cached_epoch)",
        "offsetof(PbRuntime, standby_pause)",
    ]
    pb_o = query_c_offsets([pb_src, pb_inc], '#include "runtime.h"', pb_exprs)

    # 3. FilmSim runtime context + z8_native_filmsim_photo
    fs_c = (fs_root / "src/runtime/filmsim_runtime.c").read_text()
    st_start = fs_c.index("struct filmsim_runtime_context {")
    st_end = fs_c.index("};", st_start) + 2
    fs_struct_def = fs_c[st_start:st_end]
    if "FsLcdSharedFrame" in fs_struct_def:
        sh_end = fs_c.index("} FsLcdSharedFrame;") + len("} FsLcdSharedFrame;")
        sh_start = fs_c.rindex("typedef struct {", 0, sh_end)
        fs_struct_def = fs_c[sh_start:sh_end] + "\n" + fs_struct_def
    fs_hdr = (
        "#include <stdatomic.h>\n"
        '#include "filmsim_runtime.h"\n'
        '#include "z8_native_filmsim_photo.h"\n'
        '#include "z8_xm6_bridge.h"\n'
        '#include "z8_zf_grain.h"\n'
        '#include "z8_filmsim_pipeline.h"\n'
        '#include "z8_filmsim_stages.h"\n'
        '#include "z8_filmsim_assets.h"\n'
        '#include "ui/live_ui.h"\n'
        '#include "capture/native_capture.h"\n'
        '#include "codec/native_files.h"\n'
        '#include "v71r7_lut_abi.h"\n'
        '#include "lut_runtime.h"\n'
        '#include "layer0_provider.h"\n'
        + fs_struct_def + "\n"
    )
    fs_exprs = [
        "sizeof(struct filmsim_runtime_context)",
        "offsetof(struct filmsim_runtime_context, magic)",
        "offsetof(struct filmsim_runtime_context, size)",
        "offsetof(struct filmsim_runtime_context, pool_suspended)",
        "offsetof(struct filmsim_runtime_context, lv_cancel)",
        "offsetof(struct filmsim_runtime_context, photo)",
        "offsetof(struct filmsim_runtime_context, photo_slot1)",
        "offsetof(struct filmsim_runtime_context, arena_blk.handle)",
        "offsetof(struct filmsim_runtime_context, arena_blk.cpu)",
        "offsetof(struct filmsim_runtime_context, arena_blk.actual)",
        "offsetof(struct filmsim_runtime_context, arena_blk.used)",
        "offsetof(struct filmsim_runtime_context, xm6)",
        "offsetof(struct filmsim_runtime_context, xm6.pool_suspended)",
        "offsetof(struct filmsim_runtime_context, xm6.still_hung_dma)",
        "offsetof(struct filmsim_runtime_context, xm6.req_in_flight)",
        "offsetof(struct filmsim_runtime_context, xm6.ext_ws_blk.handle)",
        "offsetof(struct filmsim_runtime_context, asset_readers)",
        "sizeof(struct z8_native_filmsim_photo)",
        "offsetof(struct z8_native_filmsim_photo, lock)",
        "offsetof(struct z8_native_filmsim_photo, phase)",
        "offsetof(struct z8_native_filmsim_photo, reason)",
        "offsetof(struct z8_native_filmsim_photo, cancel)",
        "offsetof(struct z8_native_filmsim_photo, committed)",
        "offsetof(struct z8_native_filmsim_photo, retire)",
        "offsetof(struct z8_native_filmsim_photo, outer)",
        "offsetof(struct z8_native_filmsim_photo, active_engines)",
        "offsetof(struct z8_native_filmsim_photo, cleanup_active)",
        "offsetof(struct z8_native_filmsim_photo, source_gate)",
        "offsetof(struct z8_native_filmsim_photo, block_count)",
        "offsetof(struct z8_native_filmsim_photo, blocks)",
        "sizeof(struct z8_nfsp_allocation)",
        "offsetof(struct z8_nfsp_allocation, handle)",
        "offsetof(struct z8_native_filmsim_photo, workspace)",
        "offsetof(struct z8_native_filmsim_photo, ops.release)",
    ]
    fs_o = query_c_offsets(
        [fs_root / "src/include", fs_root / "src/runtime", fs_root / "src/photo", fs_root / "src/xm6",
         fs_root / "src/pipeline", fs_root / "src/zf_grain", fs_root / "src/hdf",
         src_fix37, src_fix37 / "codec/freestanding", lut_core, lut_prev, pb_inc],
        fs_hdr, fs_exprs,
    )

    # 4. LutCoreCtx
    lr_c = (lut_core / "lut_runtime.c").read_text()
    lc_s = lr_c.index("typedef struct {\n    uint32_t magic;")
    lc_e = lr_c.index("} LutCoreCtx;", lc_s) + len("} LutCoreCtx;")
    lc_hdr = (
        "#include <stdatomic.h>\n"
        '#include "v71r7_lut_abi.h"\n'
        '#include "lut_runtime.h"\n'
        '#include "smp.h"\n'
        '#include "cube.h"\n'
        '#include "z8_xm6_bridge.h"\n'
        "#define LUT_RETIRED_CUBE_CAP 8u\n"
        + lr_c[lc_s:lc_e] + "\n"
    )
    lc_exprs = [
        "sizeof(LutCoreCtx)",
        "offsetof(LutCoreCtx, magic)",
        "offsetof(LutCoreCtx, rw_lock)",
        "offsetof(LutCoreCtx, active)",
        "offsetof(LutCoreCtx, generation)",
        "offsetof(LutCoreCtx, is_1d_separable)",
        "offsetof(LutCoreCtx, active_cube)",
    ]
    lc_o = query_c_offsets([lut_core, fs_root / "src/xm6", fs_root / "src/include",
                            fs_root / "src/pipeline", fs_root / "src/photo",
                            fs_root / "src/zf_grain", fs_root / "src/hdf", pb_inc], lc_hdr, lc_exprs)

    # 5. Layer0Ctx
    l0_c = (lut_prev / "layer0_provider.c").read_text()
    l0_e = l0_c.index("} Layer0Ctx;") + len("} Layer0Ctx;")
    l0_s = l0_c.index("typedef struct {\n    _Atomic uint64_t seq;")
    l0_hdr = (
        "#include <stdatomic.h>\n"
        '#include "v71r7_lut_abi.h"\n'
        '#include "layer0_provider.h"\n'
        '#include "photo_workspace.h"\n'
        "#define HISTORY 8U\n"
        "#define BANKS PHOTO_WORKSPACE_PREVIEW_BANKS\n"
        "#define NO_ROUTE 2U\n"
        + l0_c[l0_s:l0_e] + "\n"
    )
    l0_exprs = [
        "sizeof(Layer0Ctx)",
        "offsetof(Layer0Ctx, magic)",
        "offsetof(Layer0Ctx, size)",
        "offsetof(Layer0Ctx, metrics.quarantined)",
        "offsetof(Layer0Ctx, busy)",
        "offsetof(Layer0Ctx, pool_suspended)",
        "offsetof(Layer0Ctx, pool.state)",
        "offsetof(Layer0Ctx, pool.handle)",
        "offsetof(Layer0Ctx, view.cpu)",
    ]
    l0_o = query_c_offsets([lut_prev, lut_core, pb_inc], l0_hdr, l0_exprs)

    return rt_o, pb_o, fs_o, lc_o, l0_o


RT_O, PB_O, FS_O, LC_O, L0_O = query_all_offsets()
assert PB_O["sizeof(PbRuntime)"] == 0x25C8, hex(PB_O["sizeof(PbRuntime)"])
assert RT_O["sizeof(UiState)"] == 38448, RT_O["sizeof(UiState)"]
assert RT_O["sizeof(struct live_runtime)"] == 23904, RT_O["sizeof(struct live_runtime)"]

CALLEE_X = [UC_ARM64_REG_X19 + i for i in range(11)]
CALLEE_SENTINELS = {r: 0xC000000000000000 | (idx << 8) | 0xA5 for idx, r in enumerate(CALLEE_X, start=19)}

checks: list[dict] = []


def record(group: str, name: str, cond: bool, detail: str = "") -> None:
    assert cond, f"FAIL [{group}] {name}: {detail}"
    checks.append({"group": group, "name": name, "passed": True, "detail": detail})


def make_uc() -> Uc:
    u = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    u.mem_map(BASE, (len(MAIN) + 0xFFF) & ~0xFFF)
    u.mem_write(BASE, MAIN)
    u.reg_write(UC_ARM64_REG_CPACR_EL1, 3 << 20)
    return u


def w32(u: Uc, a: int, v: int) -> None: u.mem_write(a, struct.pack("<I", v & 0xFFFFFFFF))
def w64(u: Uc, a: int, v: int) -> None: u.mem_write(a, struct.pack("<Q", v & 0xFFFFFFFFFFFFFFFF))
def r32(u: Uc, a: int) -> int: return struct.unpack("<I", u.mem_read(a, 4))[0]
def r64(u: Uc, a: int) -> int: return struct.unpack("<Q", u.mem_read(a, 8))[0]


def call_checked(u: Uc, va: int, stop: int, sp0: int, *args: int, max_insns: int = 400000, signed32: bool = False) -> int:
    for r, val in CALLEE_SENTINELS.items():
        u.reg_write(r, val)
    for i, a in enumerate(args):
        u.reg_write(UC_ARM64_REG_X0 + i, a & 0xFFFFFFFFFFFFFFFF)
    u.reg_write(UC_ARM64_REG_SP, sp0)
    u.reg_write(UC_ARM64_REG_X30, stop)
    u.emu_start(va, stop, count=max_insns)
    assert u.reg_read(UC_ARM64_REG_PC) == stop, f"Stopped at {u.reg_read(UC_ARM64_REG_PC):#x} != {stop:#x}"
    assert u.reg_read(UC_ARM64_REG_SP) == sp0, "SP corrupted"
    for r, val in CALLEE_SENTINELS.items():
        got = u.reg_read(r)
        assert got == val, f"Callee-saved reg {r} corrupted: {got:#x} != {val:#x}"
    v = u.reg_read(UC_ARM64_REG_X0) & 0xFFFFFFFF
    if signed32 and v >= 0x80000000:
        return v - 0x100000000
    return v


def call_checked_u64(u: Uc, va: int, stop: int, sp0: int, *args: int, max_insns: int = 400000) -> int:
    for r, val in CALLEE_SENTINELS.items():
        u.reg_write(r, val)
    for i, a in enumerate(args):
        u.reg_write(UC_ARM64_REG_X0 + i, a & 0xFFFFFFFFFFFFFFFF)
    u.reg_write(UC_ARM64_REG_SP, sp0)
    u.reg_write(UC_ARM64_REG_X30, stop)
    u.emu_start(va, stop, count=max_insns)
    assert u.reg_read(UC_ARM64_REG_PC) == stop, f"Stopped at {u.reg_read(UC_ARM64_REG_PC):#x} != {stop:#x}"
    assert u.reg_read(UC_ARM64_REG_SP) == sp0, "SP corrupted"
    for r, val in CALLEE_SENTINELS.items():
        got = u.reg_read(r)
        assert got == val, f"Callee-saved reg {r} corrupted: {got:#x} != {val:#x}"
    return u.reg_read(UC_ARM64_REG_X0)


# =============================================================================
# GROUP A: r16 Regression Checks
# =============================================================================
def run_group_a() -> None:
    verify_elf_matches_main(PB_ELF, PB_INFO, ["pb_output_initialize_global", "pb_output_valid"])
    verify_elf_matches_main(PAYLOAD_ELF, P_INFO, [
        "filmsim_wysiwyg_is_still_capturing", "z8_nfsp_class24_busy",
        "ticket_lock", "live_closed_notify", "live_try_encode",
    ])
    pb_init_va = PB_SYMS["pb_output_initialize_global"]
    pb_valid_va = PB_SYMS["pb_output_valid"]
    assert pb_init_va == 0x4019AFF0, hex(pb_init_va)
    assert decode_b(0x401A38C8) == pb_init_va
    record("A_r16_regression", "pb_output_trampoline_0x401a38c8_exact",
           decode_b(0x401A38C8) == 0x4019AFF0, f"0x401a38c8 -> B {pb_init_va:#x}")

    # --- A1: pb_output_initialize_global + pb_output_valid ---
    u = make_uc()
    SURF, STACK, STOP = 0xA08000000, 0xA09000000, 0x48000000
    for a, s in [(SURF, 0x2000), (STACK, 0x20000), (STOP, 0x1000)]:
        u.mem_map(a, s)
    w32(u, STOP, 0xD503201F)
    SP0 = STACK + 0x18000

    cur_output, list_nonempty = 1, 0
    bounds_calls: list[tuple[int, tuple[int, int, int, int]]] = []

    def h_a(uc, pc, sz, _):
        def ret(v=0):
            uc.reg_write(UC_ARM64_REG_X0, v & 0xFFFFFFFFFFFFFFFF)
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
        if pc == 0x40398570: ret(cur_output)
        elif pc == 0x403F1B18: ret(1)
        elif pc == 0x403F0DB8: ret(4)
        elif pc == 0x40340D64:
            w, h = (960, 640) if uc.reg_read(UC_ARM64_REG_W0) == 1 else (1280, 960)
            uc.mem_write(uc.reg_read(UC_ARM64_REG_X3), struct.pack("<4H", 0, 0, w, h))
            ret(1)
        elif pc == 0x40C7A304: ret(list_nonempty)
        elif pc == 0x40325E0C:
            s_arg, b_ptr = uc.reg_read(UC_ARM64_REG_X0), uc.reg_read(UC_ARM64_REG_X1)
            raw = bytes(uc.mem_read(b_ptr, 8))
            bounds_calls.append((s_arg, struct.unpack("<4H", raw)))
            uc.mem_write(s_arg + 0x10, raw)
            ret(0)
        elif pc == 0x403297E4: ret(0)

    u.hook_add(UC_HOOK_CODE, h_a)
    u.hook_add(UC_HOOK_MEM_INVALID, lambda uc, ac, ad, sz, val, _: (_ for _ in ()).throw(AssertionError(f"A MEM {ad:#x} pc={uc.reg_read(UC_ARM64_REG_PC):#x}")))

    def setup_root4(sid=0, draw48=0x40325A80, ext_b0=0x4032987C, tup=(1, 4, 4)):
        bounds_calls.clear()
        u.mem_write(SURF, bytes(0x200))
        w32(u, SURF, sid)
        w64(u, SURF + 0x48, draw48)
        w64(u, SURF + 0xB0, ext_b0)
        u.mem_write(SURF + 0x108, struct.pack("<3I", *tup))

    def rtup(): return struct.unpack("<3I", u.mem_read(SURF + 0x108, 12))

    # Bidirectional id==0 LCD <-> EVF
    cur_output, list_nonempty = 1, 0
    setup_root4(sid=0, tup=(1, 4, 4))
    rc_lcd = call_checked(u, 0x401A38C8, STOP, SP0, SURF)
    v_lcd = call_checked(u, pb_valid_va, STOP, SP0, SURF)
    cur_output = 4
    rc_evf = call_checked(u, 0x401A38C8, STOP, SP0, SURF)
    v_evf = call_checked(u, pb_valid_va, STOP, SP0, SURF)
    record("A_r16_regression", "pb_output_id0_bidirectional_lcd_evf",
           rc_lcd == 0 and v_lcd == 1 and rc_evf == 0 and v_evf == 1
           and rtup() == (1, 4, 4) and len(bounds_calls) == 2,
           f"rc=({rc_lcd},{rc_evf}) valid=({v_lcd},{v_evf}) tuple={rtup()}")

    # Non-empty child list -> FX_BUSY (5)
    cur_output, list_nonempty = 1, 1
    setup_root4(sid=0, tup=(1, 4, 4))
    rc_busy = call_checked(u, 0x401A38C8, STOP, SP0, SURF)
    record("A_r16_regression", "pb_output_nonempty_list_fx_busy",
           rc_busy == 5 and bounds_calls == [] and rtup() == (1, 4, 4), f"rc={rc_busy}")

    # Foreign id=0x1234 -> no-op FX_OK (0) & bad draw_48 -> FX_CAPABILITY (3)
    cur_output, list_nonempty = 1, 0
    setup_root4(sid=0x1234, tup=(1, 4, 4))
    rc_for = call_checked(u, 0x401A38C8, STOP, SP0, SURF)
    setup_root4(sid=0, draw48=0x40320000, tup=(1, 4, 4))
    rc_bad = call_checked(u, 0x401A38C8, STOP, SP0, SURF)
    record("A_r16_regression", "pb_output_foreign_noop_and_bad_draw48_cap",
           rc_for == 0 and rc_bad == 3 and bounds_calls == [], f"rc_for={rc_for} rc_bad={rc_bad}")

    # --- A2: filmsim_wysiwyg_is_still_capturing ---
    u2 = make_uc()
    CTX, STACK2 = 0xA0A000000, 0xA0B000000
    for a, s in [(CTX, 0x4000), (STACK2, 0x20000), (STOP, 0x1000)]:
        u2.mem_map(a, s)
    w32(u2, STOP, 0xD503201F)
    SP2 = STACK2 + 0x18000
    p0_off, p1_off = FS_O["offsetof(struct filmsim_runtime_context, photo)"], FS_O["offsetof(struct filmsim_runtime_context, photo_slot1)"]
    ph_off, rsn_off = FS_O["offsetof(struct z8_native_filmsim_photo, phase)"], FS_O["offsetof(struct z8_native_filmsim_photo, reason)"]

    def test_still_cap(p0, r0, p1, r1) -> int:
        u2.mem_write(CTX, bytes(0x2000))
        w32(u2, CTX + p0_off + ph_off, p0)
        w32(u2, CTX + p0_off + rsn_off, r0)
        w32(u2, CTX + p1_off + ph_off, p1)
        w32(u2, CTX + p1_off + rsn_off, r1)
        return call_checked(u2, P_SYMS["filmsim_wysiwyg_is_still_capturing"], STOP, SP2, CTX)

    c_single = test_still_cap(4, 0, 0, 0)
    c_double = test_still_cap(4, 0, 3, 0)
    c_oom = test_still_cap(4, 8, 0, 0)
    record("A_r16_regression", "filmsim_wysiwyg_is_still_capturing_single0_double1_oom1",
           c_single == 0 and c_double == 1 and c_oom == 1,
           f"single={c_single} double={c_double} oom={c_oom}")

    # --- A3: ticket_lock TTAS + live_closed_notify + 1.5s fallback ---
    u3 = make_uc()
    R, CS, STACK3, TWIN_PG = 0xA0C000000, 0xA0C100000, 0xA0D000000, 0xA1171B000
    for a, s in [(R, 0x10000), (CS, 0x10000), (STACK3, 0x40000), (STOP, 0x1000), (TWIN_PG, 0x1000)]:
        u3.mem_map(a, s)
    w32(u3, STOP, 0xD503201F)
    SP3 = STACK3 + 0x38000

    tl_va, tl_sz = P_SYMS["ticket_lock"], P_INFO["ticket_lock"]["st_size"]
    tl_bytes = MAIN[tl_va - BASE : tl_va - BASE + tl_sz]
    tl_yield_pc = next(tl_va + i for i in range(0, tl_sz, 4) if struct.unpack_from("<I", tl_bytes, i)[0] == 0xD503203F)
    all_now = set(P_ALL.get("now_us", []))
    sim_t, step_t, yields, clear_at = 10_000_000, 0, 0, -1
    logs: list[tuple[int, int, int]] = []

    def h_a3(uc, pc, sz, _):
        nonlocal sim_t, yields
        def ret(v=0):
            uc.reg_write(UC_ARM64_REG_X0, v & 0xFFFFFFFFFFFFFFFF)
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
        if pc == P_SYMS["live_ui_engine_get"]: ret(R)
        elif pc in all_now:
            v = sim_t; sim_t += step_t; ret(v)
        elif pc == tl_yield_pc:
            yields += 1
            if clear_at > 0 and yields == clear_at:
                w32(u3, R + RT_O["offsetof(struct live_runtime, ticket_lock)"], 0)
        elif pc == P_SYMS["rt_log"]:
            logs.append((uc.reg_read(UC_ARM64_REG_W2), uc.reg_read(UC_ARM64_REG_W3), uc.reg_read(UC_ARM64_REG_X4)))
            ret(0)

    u3.hook_add(UC_HOOK_CODE, h_a3)

    def reset_a3():
        nonlocal sim_t, step_t, yields, clear_at
        sim_t, step_t, yields, clear_at = 10_000_000, 0, 0, -1
        logs.clear()
        u3.mem_write(R, bytes(RT_O["sizeof(struct live_runtime)"]))
        u3.mem_write(CS, bytes(RT_O["sizeof(struct live_cont_state)"]))
        w32(u3, R + RT_O["offsetof(struct live_runtime, magic)"], 0x4C415231)
        w32(u3, R + RT_O["offsetof(struct live_runtime, size)"], RT_O["sizeof(struct live_runtime)"])
        w32(u3, R + RT_O["offsetof(struct live_runtime, requested)"], 1)
        w32(u3, R + RT_O["offsetof(struct live_runtime, capture.requested)"], 1)
        w32(u3, R + RT_O["offsetof(struct live_runtime, card_epoch)"], 5)
        w64(u3, R + RT_O["offsetof(struct live_runtime, cont)"], CS)
        w32(u3, CS + RT_O["offsetof(struct live_cont_state, magic)"], 0x32434D4C)
        w32(u3, CS + RT_O["offsetof(struct live_cont_state, active_tier)"], 1)

    reset_a3()
    w32(u3, R + RT_O["offsetof(struct live_runtime, ticket_lock)"], 1)
    step_t, clear_at = 2, 4
    rc_tl_acq = call_checked(u3, tl_va, STOP, SP3, R)
    y_acq = yields
    reset_a3()
    w32(u3, R + RT_O["offsetof(struct live_runtime, ticket_lock)"], 1)
    step_t = 5
    rc_tl_to = call_checked(u3, tl_va, STOP, SP3, R)
    record("A_r16_regression", "ticket_lock_ttas_acquire_and_30us_timeout",
           rc_tl_acq == 1 and y_acq == 4 and rc_tl_to == 0 and yields == 6,
           f"acq=({rc_tl_acq},y={y_acq}) to=({rc_tl_to},y={yields})")

    reset_a3()
    tbase = CS + RT_O["offsetof(struct live_cont_state, ext_tickets)"]
    jbase = CS + RT_O["offsetof(struct live_cont_state, jobs)"]
    w32(u3, jbase + RT_O["offsetof(struct live_cap_job, state)"], 2)
    w32(u3, jbase + RT_O["offsetof(struct live_cap_job, seq_id)"], 1)
    w64(u3, jbase + RT_O["offsetof(struct live_cap_job, ready_since_us)"], 50_000_000)
    w32(u3, jbase + RT_O["offsetof(struct live_cap_job, ticket_floor)"], 9)
    w64(u3, tbase + RT_O["offsetof(struct live_ticket, descriptor)"], 0xA049D55B0)
    w64(u3, tbase + RT_O["offsetof(struct live_ticket, generation)"], 10)
    w64(u3, tbase + RT_O["offsetof(struct live_ticket, size)"], 4_500_000)
    w32(u3, tbase + RT_O["offsetof(struct live_ticket, card_epoch)"], 5)
    w32(u3, tbase + RT_O["offsetof(struct live_ticket, open)"], 1)
    u3.mem_write(tbase + RT_O["offsetof(struct live_ticket, path)"], b"DSC_0001.JPG\x00")
    sim_t = 50_000_000
    call_checked(u3, P_SYMS["live_closed_notify"], STOP, SP3, 0xA049D55B0)
    stamped = r64(u3, tbase + RT_O["offsetof(struct live_ticket, success_us)"])
    sim_t = 51_500_000
    call_checked(u3, P_SYMS["live_try_encode"], STOP, SP3, R)
    record("A_r16_regression", "live_closed_notify_and_1500ms_fallback",
           stamped == 50_000_000
           and r32(u3, tbase + RT_O["offsetof(struct live_ticket, open)"]) == 0
           and any(e[1] == 0x50494E for e in logs),
           f"stamped={stamped} open={r32(u3, tbase + RT_O['offsetof(struct live_ticket, open)'])} logs={logs}")


# =============================================================================
# GROUP B: Issue #1 Real-Binary Standby/Wake & C64/PB Checks
# =============================================================================
def run_group_b() -> None:
    verify_elf_matches_main(PAYLOAD_ELF, P_INFO, [
        "v71r7_power_sync_hook_c", "live_runtime_power_off_sync",
        "live_runtime_standby_resume", "live_ui_system_dispatch", "flag_step",
    ])
    verify_elf_matches_main(PB_ELF, PB_INFO, ["pb_system_notify"])

    # --- B1: v71r7_power_sync_hook_c(10, 3) strict ordering BEFORE stock 0x40d60e94 ---
    u = make_uc()
    STOP, STACK = 0x48000000, 0xA09000000
    for a, s in [(STOP, 0x1000), (STACK, 0x20000), (0xA11640000, 0x4000), (0xA032B5000, 0x2000)]:
        u.mem_map(a, s)
    w32(u, STOP, 0xD503201F)
    SP0 = STACK + 0x18000
    order: list[str] = []

    def h_b1(uc, pc, sz, _):
        def ret(v=0):
            uc.reg_write(UC_ARM64_REG_X0, v & 0xFFFFFFFFFFFFFFFF)
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
        if pc == P_SYMS["live_runtime_power_off_sync"]:
            order.append("live_runtime_power_off_sync"); ret(0)
        elif pc == P_SYMS["filmsim_runtime_pool_suspend"]:
            order.append("filmsim_runtime_pool_suspend"); ret(0)
        elif pc == P_SYMS["v71r7_layer0_power_off_sync"]:
            order.append("v71r7_layer0_power_off_sync"); ret(0)
        elif pc == 0x40D60E94:  # stock power sync
            order.append(f"stock_0x40d60e94({uc.reg_read(UC_ARM64_REG_W0)},{uc.reg_read(UC_ARM64_REG_X1)})"); ret(0)

    u.hook_add(UC_HOOK_CODE, h_b1)
    call_checked(u, P_SYMS["v71r7_power_sync_hook_c"], STOP, SP0, 10, 3)
    record("B_issue1_standby_wake", "power_sync_hook_c_10_3_calls_all3_before_stock",
           order == ["live_runtime_power_off_sync", "filmsim_runtime_pool_suspend",
                     "v71r7_layer0_power_off_sync", "stock_0x40d60e94(10,3)"],
           f"order={order}")

    # --- B2 & B3 & B4: live_runtime_power_off_sync, live_ui_system_dispatch (ev=7/8/14/15), flag_step ---
    u2 = make_uc()
    R, CS, UI, CP, REG, ROOT_PGS, MSG, STACK2 = (
        0xA05000000, 0xA05040000, 0xA05060000, 0xA05080000,
        0xA05090000, 0xA05100000, 0xA05180000, 0xA06000000,
    )
    for a, s in [
        (STOP, 0x1000), (R, 0x10000), (CS, 0x10000), (UI, 0x10000), (CP, 0x2000),
        (REG, 0x1000), (ROOT_PGS, 0x20000), (MSG, 0x1000), (STACK2, 0x40000),
        (0xA032B5000, 0x2000), (0xA02983000, 0x1000), (0xA02D4C000, 0x1000),
        (0xA1171B000, 0x1000), (0xA11640000, 0x4000), (0xA02D30000, 0x10000),
        (0xA02E98000, 0x2000), (0xA02E7E000, 0x4000),
    ]:
        u2.mem_map(a, s)
    w32(u2, STOP, 0xD503201F)
    SP2 = STACK2 + 0x38000

    # Fake file-ops stubs for flag_step Card I/O tracking
    F_STUBS = 0xA05190000
    u2.mem_map(F_STUBS, 0x1000)
    STUB_OPEN_R, STUB_CREATE, STUB_READ, STUB_WRITE, STUB_CLOSE, STUB_REMOVE = (
        F_STUBS + 0x00, F_STUBS + 0x10, F_STUBS + 0x20, F_STUBS + 0x30, F_STUBS + 0x40, F_STUBS + 0x50
    )
    for sa in (STUB_OPEN_R, STUB_CREATE, STUB_READ, STUB_WRITE, STUB_CLOSE, STUB_REMOVE):
        w32(u2, sa, 0xD65F03C0)

    b_ev = {}
    sim_dly_quiet_at = 0

    def h_b2(uc, pc, sz, _):
        def ret(v=0):
            uc.reg_write(UC_ARM64_REG_X0, v & 0xFFFFFFFFFFFFFFFF)
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
        if pc == P_SYMS["live_runtime_power_off_sync"]:
            b_ev["power_off_sync_calls"] += 1
        elif pc == P_SYMS["live_runtime_standby_resume"]:
            b_ev["standby_resume_calls"] += 1
        elif pc == P_SYMS["filmsim_runtime_pool_resume"]:
            b_ev["fs_resume_calls"] += 1
            ret(0)
        elif pc == 0x401A6908:
            b_ev["c64_proxy_calls"] += 1
            ret(0)
        elif pc == 0x403F96A8:
            b_ev["c64_restore_pcs"].append(uc.reg_read(UC_ARM64_REG_W0))
            ret(0)
        elif pc == 0x401D6000:
            b_ev["tramp_401d6000"] += 1
            ret(0x770007)
        elif pc == P_SYMS["live_old_system_dispatch"]:
            mp = uc.reg_read(UC_ARM64_REG_X0)
            b_ev["old_dispatch"].append(r32(u2, mp + 32) if mp else -1)
            ret(0x880000)
        elif pc == 0x40187B00:  # dly_tsk
            b_ev["dly_calls"] += 1
            if sim_dly_quiet_at > 0 and b_ev["dly_calls"] >= sim_dly_quiet_at:
                # Worker finished draining audio_z8, HW state 0xa02d4cb48, and flag_req 1->2
                w32(u2, R + RT_O["offsetof(struct live_runtime, audio_z8.phase)"], 0)
                w32(u2, 0xA02D4CB48, 1)
                if r32(u2, R + RT_O["offsetof(struct live_runtime, flag_req)"]) == 1:
                    w32(u2, R + RT_O["offsetof(struct live_runtime, flag_req)"], 2)
                    w32(u2, R + RT_O["offsetof(struct live_runtime, flag_n)"], 32)
            ret(0)
        elif pc == P_SYMS["live_native_file_ops"]:
            # Populate live_file_ops struct with our tracked stubs (opaque=x1, open_read=+8, create=+16, seek=+24, read=+32, write=+40, close=+48, remove=+56)
            ops_ptr, ctx_ptr = uc.reg_read(UC_ARM64_REG_X0), uc.reg_read(UC_ARM64_REG_X1)
            u2.mem_write(ops_ptr, bytes(96))
            w64(u2, ops_ptr + 0, ctx_ptr)
            w64(u2, ops_ptr + 8, STUB_OPEN_R)
            w64(u2, ops_ptr + 16, STUB_CREATE)
            w64(u2, ops_ptr + 32, STUB_READ)
            w64(u2, ops_ptr + 40, STUB_WRITE)
            w64(u2, ops_ptr + 48, STUB_CLOSE)
            w64(u2, ops_ptr + 56, STUB_REMOVE)
            ret(0)
        elif pc == STUB_OPEN_R:
            b_ev["card_io"].append("open_read"); ret(1)
        elif pc == STUB_CREATE:
            b_ev["card_io"].append("create_exclusive")
            w32(u2, uc.reg_read(UC_ARM64_REG_X2), 42)
            ret(0)
        elif pc == STUB_WRITE:
            b_ev["card_io"].append("write")
            nbytes = uc.reg_read(UC_ARM64_REG_X3)
            w64(u2, uc.reg_read(UC_ARM64_REG_X4), nbytes)
            ret(0)
        elif pc == STUB_CLOSE:
            b_ev["card_io"].append("close"); ret(0)
        elif pc == STUB_REMOVE:
            b_ev["card_io"].append("remove"); ret(0)
        elif pc == P_SYMS["rt_log"]:
            ret(0)

    u2.hook_add(UC_HOOK_CODE, h_b2)
    u2.hook_add(UC_HOOK_MEM_INVALID, lambda uc, ac, ad, sz, val, _: (_ for _ in ()).throw(AssertionError(f"B MEM {ad:#x} pc={uc.reg_read(UC_ARM64_REG_PC):#x} lr={uc.reg_read(UC_ARM64_REG_X30):#x}")))

    def reset_b2():
        nonlocal sim_dly_quiet_at
        sim_dly_quiet_at = 2
        b_ev.clear()
        b_ev.update(power_off_sync_calls=0, standby_resume_calls=0, fs_resume_calls=0,
                    c64_proxy_calls=0, c64_restore_pcs=[], tramp_401d6000=0,
                    old_dispatch=[], dly_calls=0, card_io=[])
        u2.mem_write(R, bytes(RT_O["sizeof(struct live_runtime)"]))
        u2.mem_write(CS, bytes(RT_O["sizeof(struct live_cont_state)"]))
        u2.mem_write(UI, bytes(RT_O["sizeof(UiState)"]))
        u2.mem_write(CP, bytes(RT_O["sizeof(CorePrefix)"]))
        u2.mem_write(REG, bytes(64))
        u2.mem_write(ROOT_PGS, bytes(0x10000))
        u2.mem_write(0xA02D4C000, bytes(0x1000))
        u2.mem_write(0xA1171B000, bytes(0x1000))
        # Wire real core_root() -> FxRegistry -> UiState -> live_runtime
        w64(u2, 0xA032B50C8 + 16, ROOT_PGS)
        w64(u2, ROOT_PGS + 663 * 96 + 80, CP)
        w32(u2, CP + RT_O["offsetof(CorePrefix, setup.count)"], 46)
        w32(u2, CP + RT_O["offsetof(CorePrefix, magic)"], 0x465A394D)
        w32(u2, CP + RT_O["offsetof(CorePrefix, installed)"], 1)
        w32(u2, CP + RT_O["offsetof(CorePrefix, phase)"], 2)
        w64(u2, CP + RT_O["offsetof(CorePrefix, events)"] + 46 * 8, REG)
        w32(u2, REG + 0, 0x47525846)
        w32(u2, REG + 4, 64)
        w64(u2, REG + 8, UI)
        w32(u2, UI + RT_O["offsetof(UiState, magic)"], 0x4C50554B)
        w64(u2, UI + RT_O["offsetof(UiState, engine)"], R)
        w32(u2, R + RT_O["offsetof(struct live_runtime, magic)"], 0x4C415231)
        w32(u2, R + RT_O["offsetof(struct live_runtime, size)"], RT_O["sizeof(struct live_runtime)"])
        w32(u2, R + RT_O["offsetof(struct live_runtime, requested)"], 1)
        w32(u2, R + RT_O["offsetof(struct live_runtime, task_started)"], 1)
        w64(u2, R + RT_O["offsetof(struct live_runtime, cont)"], CS)
        w32(u2, CS + RT_O["offsetof(struct live_cont_state, magic)"], 0x32434D4C)
        w32(u2, CS + RT_O["offsetof(struct live_cont_state, active_tier)"], 1)

    # B2: live_runtime_power_off_sync sets standby_pause=1 (r & u), power_abort=1, flag_req=1, drains cleanly
    reset_b2()
    w32(u2, R + RT_O["offsetof(struct live_runtime, audio_z8.phase)"], 2)  # active audio_z8
    w32(u2, 0xA02D4CB48, 3)  # audio HW active
    sim_dly_quiet_at = 3
    call_checked(u2, P_SYMS["live_runtime_power_off_sync"], STOP, SP2)
    record("B_issue1_standby_wake", "live_runtime_power_off_sync_pauses_and_waits_for_quiet",
           r32(u2, R + RT_O["offsetof(struct live_runtime, standby_pause)"]) == 1
           and r32(u2, UI + RT_O["offsetof(UiState, standby_pause)"]) == 1
           and r32(u2, CS + RT_O["offsetof(struct live_cont_state, power_abort)"]) == 1
           and r32(u2, R + RT_O["offsetof(struct live_runtime, flag_req)"]) == 2
           and b_ev["dly_calls"] == 3,
           f"r_sp={r32(u2, R + RT_O['offsetof(struct live_runtime, standby_pause)'])} "
           f"u_sp={r32(u2, UI + RT_O['offsetof(UiState, standby_pause)'])} dly={b_ev['dly_calls']}")

    # B3: live_ui_system_dispatch ev=7 -> ev=8 -> ev=14 -> ev=15
    def send_ev(ev_id: int) -> int:
        u2.mem_write(MSG, bytes(64))
        w32(u2, MSG + 32, ev_id)
        return call_checked_u64(u2, P_SYMS["live_ui_system_dispatch"], STOP, SP2, MSG, 0)

    reset_b2()
    sim_dly_quiet_at = 1
    w32(u2, 0xA02983CF8, 0x1005)
    w32(u2, 0xA02983CFC, 0x0200)  # < 0x1000 stock slot: must NOT be restored via 0x403f96a8
    rc7 = send_ev(7)
    record("B_issue1_standby_wake", "sys_dispatch_ev7_power_off_sync_c64_save_swap_and_trampoline",
           rc7 == 0x770007 and b_ev["power_off_sync_calls"] == 1
           and r32(u2, UI + RT_O["offsetof(UiState, c64_saved_photo_pc)"]) == 0x1005
           and r32(u2, UI + RT_O["offsetof(UiState, c64_saved_video_pc)"]) == 0x0200
           and b_ev["c64_proxy_calls"] == 1
           and r32(u2, UI + RT_O["offsetof(UiState, standby_kept)"]) == 1
           and b_ev["tramp_401d6000"] == 1 and b_ev["old_dispatch"] == [],
           f"rc={rc7:#x} kept={r32(u2, UI + RT_O['offsetof(UiState, standby_kept)'])} c64={b_ev['c64_proxy_calls']}")

    # ev=8: 0 Card I/O, no flag_park(0), standby_pause stays 1
    rc8 = send_ev(8)
    record("B_issue1_standby_wake", "sys_dispatch_ev8_zero_io_keeps_standby_pause",
           rc8 == 0x880000 and b_ev["old_dispatch"] == [8]
           and r32(u2, R + RT_O["offsetof(struct live_runtime, standby_pause)"]) == 1
           and r32(u2, UI + RT_O["offsetof(UiState, standby_pause)"]) == 1
           and r32(u2, R + RT_O["offsetof(struct live_runtime, flag_req)"]) == 2
           and b_ev["card_io"] == [],
           f"r_sp={r32(u2, R + RT_O['offsetof(struct live_runtime, standby_pause)'])} flag_req={r32(u2, R + RT_O['offsetof(struct live_runtime, flag_req)'])}")

    # ev=14: does NOT call 0x401a6908 (count stays 1 from ev=7)
    rc14 = send_ev(14)
    record("B_issue1_standby_wake", "sys_dispatch_ev14_no_0x401a6908_call",
           rc14 == 0x880000 and b_ev["c64_proxy_calls"] == 1
           and r32(u2, UI + RT_O["offsetof(UiState, shutdown)"]) == 0,
           f"c64_proxy_calls={b_ev['c64_proxy_calls']}")

    # ev=15: calls live_runtime_standby_resume(), clears standby_pause & power_abort, sets flag_req=3,
    # calls filmsim_runtime_pool_resume(), restores C64 PC >= 0x1000 only ([0x1005])
    rc15 = send_ev(15)
    record("B_issue1_standby_wake", "sys_dispatch_ev15_standby_resume_async_flag_and_c64_restore",
           rc15 == 0x880000 and b_ev["standby_resume_calls"] == 1
           and b_ev["fs_resume_calls"] == 1
           and r32(u2, R + RT_O["offsetof(struct live_runtime, standby_pause)"]) == 0
           and r32(u2, UI + RT_O["offsetof(UiState, standby_pause)"]) == 0
           and r32(u2, CS + RT_O["offsetof(struct live_cont_state, power_abort)"]) == 0
           and r32(u2, R + RT_O["offsetof(struct live_runtime, flag_req)"]) == 3
           and b_ev["c64_restore_pcs"] == [0x1005]
           and r32(u2, UI + RT_O["offsetof(UiState, c64_saved_photo_pc)"]) == 0
           and r32(u2, UI + RT_O["offsetof(UiState, c64_saved_video_pc)"]) == 0,
           f"flag_req={r32(u2, R + RT_O['offsetof(struct live_runtime, flag_req)'])} c64_pcs={b_ev['c64_restore_pcs']}")

    # B4: flag_step >10s timer: 0 Card I/O when usb==0 OR standby_pause==1; restores when usb==1 && !standby_pause
    reset_b2()
    w32(u2, R + RT_O["offsetof(struct live_runtime, flag_req)"], 2)
    w32(u2, R + RT_O["offsetof(struct live_runtime, flag_n)"], 16)
    w64(u2, R + RT_O["offsetof(struct live_runtime, flag_t)"], 10_000_000)
    # Case (i): usb==0, standby_pause==0 -> 0 Card I/O
    w32(u2, UI + RT_O["offsetof(UiState, usb)"], 0)
    w32(u2, R + RT_O["offsetof(struct live_runtime, standby_pause)"], 0)
    call_checked(u2, P_SYMS["flag_step"], STOP, SP2, R, 25_000_000)
    io_usb0 = list(b_ev["card_io"])
    # Case (ii): usb==1, standby_pause==1 -> 0 Card I/O
    w32(u2, UI + RT_O["offsetof(UiState, usb)"], 1)
    w32(u2, R + RT_O["offsetof(struct live_runtime, standby_pause)"], 1)
    call_checked(u2, P_SYMS["flag_step"], STOP, SP2, R, 25_000_000)
    io_paused = list(b_ev["card_io"])
    # Case (iii): usb==1, standby_pause==0 -> restores boot-z8.flag cleanly!
    w32(u2, R + RT_O["offsetof(struct live_runtime, standby_pause)"], 0)
    call_checked(u2, P_SYMS["flag_step"], STOP, SP2, R, 25_000_000)
    record("B_issue1_standby_wake", "flag_step_10s_timer_gates_on_usb_and_standby_pause",
           io_usb0 == [] and io_paused == []
           and b_ev["card_io"] == ["create_exclusive", "write", "close"]
           and r32(u2, R + RT_O["offsetof(struct live_runtime, flag_restores)"]) == 1
           and r32(u2, R + RT_O["offsetof(struct live_runtime, flag_req)"]) == 0
           and r32(u2, R + RT_O["offsetof(struct live_runtime, flag_n)"]) == 0,
           f"usb0={io_usb0} paused={io_paused} restored={b_ev['card_io']}")

    # B5: pb_system_notify (Stage 0 pb.elf): ev=7 -> standby_pause=1, ev=8 -> stays 1, ev=15 -> 0
    u_pb = make_uc()
    PB_RT, PB_SLOT, PB_MSG, STACK_PB = 0xA05000000, 0xA05010000, 0xA05020000, 0xA06000000
    for a, s in [(STOP, 0x1000), (PB_RT, 0x10000), (PB_SLOT, 0x1000), (PB_MSG, 0x1000), (STACK_PB, 0x20000)]:
        u_pb.mem_map(a, s)
    w32(u_pb, STOP, 0xD503201F)
    SP_PB = STACK_PB + 0x18000
    u_pb.mem_write(PB_RT, bytes(PB_O["sizeof(PbRuntime)"]))
    w64(u_pb, PB_SLOT, PB_RT)
    w32(u_pb, PB_RT + PB_O["offsetof(PbRuntime, magic)"], 0x50425549)
    w32(u_pb, PB_RT + PB_O["offsetof(PbRuntime, bytes)"], PB_O["sizeof(PbRuntime)"])

    def h_pb(uc, pc, sz, _):
        def ret(v=0):
            uc.reg_write(UC_ARM64_REG_X0, v & 0xFFFFFFFFFFFFFFFF)
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
        if pc == PB_SYMS["slot_create"]: ret(PB_SLOT)

    u_pb.hook_add(UC_HOOK_CODE, h_pb)
    pb_sp_off = PB_O["offsetof(PbRuntime, standby_pause)"]

    def pb_ev(eid: int):
        u_pb.mem_write(PB_MSG, bytes(64))
        w32(u_pb, PB_MSG + 32, eid)
        call_checked(u_pb, PB_SYMS["pb_system_notify"], STOP, SP_PB, PB_MSG)

    pb_ev(7); sp7 = r32(u_pb, PB_RT + pb_sp_off); sd7 = r32(u_pb, PB_RT + PB_O["offsetof(PbRuntime, shutdown)"])
    pb_ev(8); sp8 = r32(u_pb, PB_RT + pb_sp_off)
    pb_ev(15); sp15 = r32(u_pb, PB_RT + pb_sp_off)
    record("B_issue1_standby_wake", "pb_system_notify_ev7_ev8_ev15_standby_pause",
           sp7 == 1 and sd7 == 0 and sp8 == 1 and sp15 == 0,
           f"ev7=(sp={sp7},sd={sd7}) ev8_sp={sp8} ev15_sp={sp15}")


# =============================================================================
# GROUP C: Issue #2 Real-Binary Pool-Switch / NV16-Cancel / Quarantine Checks
# =============================================================================
def run_group_c() -> None:
    verify_elf_matches_main(PAYLOAD_ELF, P_INFO, [
        "z8_nfsp_class24_busy", "z8_nfsp_cancel_pool", "z8_nfsp_reclaim_cancelled",
        "z8_nfsp_engine_begin_ex", "v71r7_lut_apply_still_nv16_oop",
        "v71r7_lut_apply_still_nv16", "v71r7_layer0_pool_suspend",
        "filmsim_runtime_pool_suspend",
    ])
    STOP, STACK = 0x48000000, 0xA09000000
    SP0 = STACK + 0x18000

    # --- C1 & C2 & C3: z8_nfsp_class24_busy, cancel_pool, reclaim_cancelled, engine_begin_ex ---
    u = make_uc()
    PHOTO, SCRATCH, REL_STUB = 0xA0A000000, 0xA0A010000, 0xA0A020000
    for a, s in [(STOP, 0x1000), (STACK, 0x20000), (PHOTO, 0x4000), (SCRATCH, 0x2000), (REL_STUB, 0x1000)]:
        u.mem_map(a, s)
    w32(u, STOP, 0xD503201F)
    w32(u, REL_STUB, 0xD65F03C0)
    released: list[int] = []

    def h_c1(uc, pc, sz, _):
        if pc == REL_STUB:
            alloc_ptr = uc.reg_read(UC_ARM64_REG_X1)
            released.append(r64(u, alloc_ptr + FS_O["offsetof(struct z8_nfsp_allocation, handle)"]))
            uc.reg_write(UC_ARM64_REG_X0, 0)
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))

    u.hook_add(UC_HOOK_CODE, h_c1)

    def reset_photo(*, phase=0, committed=0, blocks=0, active_eng=0):
        released.clear()
        u.mem_write(PHOTO, bytes(FS_O["sizeof(struct z8_native_filmsim_photo)"]))
        w32(u, PHOTO + FS_O["offsetof(struct z8_native_filmsim_photo, phase)"], phase)
        w32(u, PHOTO + FS_O["offsetof(struct z8_native_filmsim_photo, committed)"], committed)
        w32(u, PHOTO + FS_O["offsetof(struct z8_native_filmsim_photo, active_engines)"], active_eng)
        w32(u, PHOTO + FS_O["offsetof(struct z8_native_filmsim_photo, block_count)"], blocks)
        w64(u, PHOTO + FS_O["offsetof(struct z8_native_filmsim_photo, outer)"], 0xA0B000000)
        w64(u, PHOTO + FS_O["offsetof(struct z8_native_filmsim_photo, ops.release)"], REL_STUB)
        blk_sz = FS_O["sizeof(struct z8_nfsp_allocation)"]
        for i in range(blocks):
            w64(u, PHOTO + FS_O["offsetof(struct z8_native_filmsim_photo, blocks)"] + i * blk_sz
                + FS_O["offsetof(struct z8_nfsp_allocation, handle)"], 0xCAFE0001 + i)

    # C1: z8_nfsp_class24_busy tri-state
    reset_photo(phase=7, blocks=2)  # Z8_NFSP_QUARANTINE with blocks -> 2
    b_q2 = call_checked(u, P_SYMS["z8_nfsp_class24_busy"], STOP, SP0, PHOTO)
    reset_photo(phase=7, blocks=0)  # Z8_NFSP_QUARANTINE with 0 blocks -> 0
    b_q0 = call_checked(u, P_SYMS["z8_nfsp_class24_busy"], STOP, SP0, PHOTO)
    reset_photo(phase=4, blocks=1)  # Z8_NFSP_PROCESS -> 1
    b_pr = call_checked(u, P_SYMS["z8_nfsp_class24_busy"], STOP, SP0, PHOTO)
    reset_photo(phase=5, blocks=1)  # Z8_NFSP_READY -> 1
    b_rd = call_checked(u, P_SYMS["z8_nfsp_class24_busy"], STOP, SP0, PHOTO)
    record("C_issue2_pool_switch", "z8_nfsp_class24_busy_tristate",
           b_q2 == 2 and b_q0 == 0 and b_pr == 1 and b_rd == 1,
           f"quar_blk={b_q2} quar_0={b_q0} proc={b_pr} ready={b_rd}")

    # C2: z8_nfsp_cancel_pool + engine_begin_ex rejects Jobs 2..6 + reclaim_cancelled frees committed READY immediately
    reset_photo(phase=5, committed=1, blocks=2, active_eng=0)
    call_checked(u, P_SYMS["z8_nfsp_cancel_pool"], STOP, SP0, PHOTO)
    can_val = r32(u, PHOTO + FS_O["offsetof(struct z8_native_filmsim_photo, cancel)"])
    rc_eng = call_checked(u, P_SYMS["z8_nfsp_engine_begin_ex"], STOP, SP0, PHOTO, 0xA0B000000, SCRATCH, SCRATCH + 0x200, SCRATCH + 0x400, 1)
    call_checked(u, P_SYMS["z8_nfsp_reclaim_cancelled"], STOP, SP0, PHOTO, 0)
    b_after = call_checked(u, P_SYMS["z8_nfsp_class24_busy"], STOP, SP0, PHOTO)
    record("C_issue2_pool_switch", "cancel_pool_rejects_jobs2_6_and_reclaims_committed_ready",
           can_val == 2 and rc_eng == 0
           and sorted(released) == [0xCAFE0001, 0xCAFE0002]
           and r32(u, PHOTO + FS_O["offsetof(struct z8_native_filmsim_photo, block_count)"]) == 0
           and r32(u, PHOTO + FS_O["offsetof(struct z8_native_filmsim_photo, phase)"]) == 6  # Z8_NFSP_BYPASS
           and b_after == 0,
           f"cancel={can_val} eng_rc={rc_eng} released={[hex(x) for x in released]} busy_after={b_after}")

    # C3: z8_nfsp_reclaim_cancelled(p, can_free_quar=0 vs 1) on QUARANTINE
    reset_photo(phase=7, committed=0, blocks=2, active_eng=0)
    call_checked(u, P_SYMS["z8_nfsp_reclaim_cancelled"], STOP, SP0, PHOTO, 0)
    kept_blks = r32(u, PHOTO + FS_O["offsetof(struct z8_native_filmsim_photo, block_count)"])
    kept_rel = list(released)
    call_checked(u, P_SYMS["z8_nfsp_reclaim_cancelled"], STOP, SP0, PHOTO, 1)
    freed_blks = r32(u, PHOTO + FS_O["offsetof(struct z8_native_filmsim_photo, block_count)"])
    b_q_after = call_checked(u, P_SYMS["z8_nfsp_class24_busy"], STOP, SP0, PHOTO)
    record("C_issue2_pool_switch", "reclaim_cancelled_quarantine_respects_can_free_quar",
           kept_blks == 2 and kept_rel == [] and freed_blks == 0
           and sorted(released) == [0xCAFE0001, 0xCAFE0002] and b_q_after == 0,
           f"can0=(blks={kept_blks},rel={kept_rel}) can1=(blks={freed_blks},rel={[hex(x) for x in released]},busy={b_q_after})")

    # --- C4: v71r7_lut_apply_still_nv16_oop & v71r7_lut_apply_still_nv16 (-1 suspended, -2 undrained SMP) ---
    u_lut = make_uc()
    ANC = 0xA11640000
    LCTX, CUBE, YBUF, UVBUF, CACHE, GENP = 0xA0A000000, 0xA0A010000, 0xA0A020000, 0xA0A040000, 0xA0A060000, 0xA0A070000
    for a, s in [(STOP, 0x1000), (STACK, 0x20000), (ANC, 0x4000), (LCTX, 0x2000),
                 (CUBE, 0x1000), (YBUF, 0x20000), (UVBUF, 0x20000), (CACHE, 0x10000), (GENP, 0x1000)]:
        u_lut.mem_map(a, s)
    w32(u_lut, STOP, 0xD503201F)
    smp_ret = 0

    def h_lut(uc, pc, sz, _):
        def ret(v=0):
            uc.reg_write(UC_ARM64_REG_X0, v & 0xFFFFFFFFFFFFFFFF)
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
        if pc == 0x401CCDE4: ret(1)  # lut module loaded
        elif pc == P_SYMS["v71r7_smp_ensure_started"]: ret(1)
        elif pc == P_SYMS["v71r7_smp_run_stripes_copy"]: ret(smp_ret)

    u_lut.hook_add(UC_HOOK_CODE, h_lut)
    u_lut.hook_add(UC_HOOK_MEM_INVALID, lambda uc, ac, ad, sz, val, _: (_ for _ in ()).throw(AssertionError(f"C4 MEM {ad:#x} pc={uc.reg_read(UC_ARM64_REG_PC):#x}")))

    def setup_lut_ctx(pool_susp: bool):
        u_lut.mem_write(ANC, bytes(64))
        w32(u_lut, ANC + 0, 0x56373137)  # V71R7_ANCHOR_MAGIC
        w32(u_lut, ANC + 4, 2 if pool_susp else 0)  # V71R7_ANCHOR_FLAG_POOL_SUSPENDED = bit1
        w64(u_lut, ANC + 8, LCTX)
        u_lut.mem_write(LCTX, bytes(LC_O["sizeof(LutCoreCtx)"]))
        w32(u_lut, LCTX + LC_O["offsetof(LutCoreCtx, magic)"], 0x4C555437)
        w32(u_lut, LCTX + LC_O["offsetof(LutCoreCtx, active)"], 1)
        w32(u_lut, LCTX + LC_O["offsetof(LutCoreCtx, generation)"], 7)
        w64(u_lut, LCTX + LC_O["offsetof(LutCoreCtx, active_cube)"], CUBE)
        w32(u_lut, GENP, 7)

    def call_nv16_oop() -> int:
        # 14 args: x0..x7 + 6 stack args
        sp_call = SP0 - 0x40
        stack_args = [64, 64, 64, 64, CACHE, GENP]
        for idx, sv in enumerate(stack_args):
            w64(u_lut, sp_call + idx * 8, sv)
        return call_checked(u_lut, P_SYMS["v71r7_lut_apply_still_nv16_oop"], STOP, sp_call,
                            YBUF, UVBUF, 0, 0, YBUF, UVBUF, 0, 0, signed32=True)

    setup_lut_ctx(pool_susp=True)
    rc_oop_s = call_nv16_oop()
    rc_ip_s = call_checked(u_lut, P_SYMS["v71r7_lut_apply_still_nv16"], STOP, SP0,
                           YBUF, UVBUF, 64, 64, 64, 64, CACHE, GENP, signed32=True)
    setup_lut_ctx(pool_susp=False)
    smp_ret = 1  # undrained SMP!
    rc_oop_u = call_nv16_oop()
    rc_ip_u = call_checked(u_lut, P_SYMS["v71r7_lut_apply_still_nv16"], STOP, SP0,
                           YBUF, UVBUF, 64, 64, 64, 64, CACHE, GENP, signed32=True)
    record("C_issue2_pool_switch", "nv16_oop_and_inplace_suspend_minus1_and_undrained_minus2",
           rc_oop_s == -1 and rc_ip_s == -1 and rc_oop_u == -2 and rc_ip_u == -2,
           f"susp=(oop={rc_oop_s},ip={rc_ip_s}) undrained=(oop={rc_oop_u},ip={rc_ip_u})")

    # --- C5: v71r7_layer0_pool_suspend tri-state 0 / 1 / 2 ---
    u_l0 = make_uc()
    L0CTX = 0xA0A000000
    for a, s in [(STOP, 0x1000), (STACK, 0x20000), (ANC, 0x4000), (L0CTX, 0x4000), (0xA02E70000, 0xA000)]:
        u_l0.mem_map(a, s)
    w32(u_l0, STOP, 0xD503201F)
    sleep_force_fail = False

    def h_l0(uc, pc, sz, _):
        def ret(v=0):
            uc.reg_write(UC_ARM64_REG_X0, v & 0xFFFFFFFFFFFFFFFF)
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
        if pc == 0x40187B00:  # SLEEP_MS
            ret(1 if sleep_force_fail else 0)

    u_l0.hook_add(UC_HOOK_CODE, h_l0)
    u_l0.hook_add(UC_HOOK_MEM_INVALID, lambda uc, ac, ad, sz, val, _: (_ for _ in ()).throw(AssertionError(f"C5 MEM {ad:#x} pc={uc.reg_read(UC_ARM64_REG_PC):#x} lr={uc.reg_read(UC_ARM64_REG_X30):#x}")))

    def setup_l0(*, busy=0, ws_state=0, quar_metric=0, view_cpu=0):
        u_l0.mem_write(ANC, bytes(0x2000))
        w32(u_l0, ANC + 0, 0x56373137)
        w64(u_l0, ANC + 16, L0CTX)
        u_l0.mem_write(L0CTX, bytes(L0_O["sizeof(Layer0Ctx)"]))
        w32(u_l0, L0CTX + L0_O["offsetof(Layer0Ctx, magic)"], 0x4C305637)
        w32(u_l0, L0CTX + L0_O["offsetof(Layer0Ctx, size)"], L0_O["sizeof(Layer0Ctx)"])
        w32(u_l0, L0CTX + L0_O["offsetof(Layer0Ctx, busy)"], busy)
        w32(u_l0, L0CTX + L0_O["offsetof(Layer0Ctx, pool.state)"], ws_state)
        w32(u_l0, L0CTX + L0_O["offsetof(Layer0Ctx, metrics.quarantined)"], quar_metric)
        w64(u_l0, L0CTX + L0_O["offsetof(Layer0Ctx, view.cpu)"], view_cpu)

    sleep_force_fail = False
    setup_l0(busy=0, ws_state=0, quar_metric=0, view_cpu=0)  # drained -> 0
    l0_0 = call_checked(u_l0, P_SYMS["v71r7_layer0_pool_suspend"], STOP, SP0, signed32=True)
    sleep_force_fail = True  # break loop immediately on SLEEP_MS(1) when busy held
    setup_l0(busy=1, ws_state=3 << 24, quar_metric=0, view_cpu=0xA0B000000)  # WS_OPEN + busy held -> 1
    l0_1 = call_checked(u_l0, P_SYMS["v71r7_layer0_pool_suspend"], STOP, SP0, signed32=True)
    sleep_force_fail = False
    setup_l0(busy=0, ws_state=6 << 24, quar_metric=1, view_cpu=0xA0B000000)  # WS_QUARANTINED -> 2
    l0_2 = call_checked(u_l0, P_SYMS["v71r7_layer0_pool_suspend"], STOP, SP0, signed32=True)
    record("C_issue2_pool_switch", "v71r7_layer0_pool_suspend_tristate_0_1_2",
           l0_0 == 0 and l0_1 == 1 and l0_2 == 2, f"drained={l0_0} busy={l0_1} quar={l0_2}")

    # --- C6: filmsim_runtime_pool_suspend returns 0 when drained and exact residual bitmask when held/quarantined ---
    u_fs = make_uc()
    FS_CTX, FS_SLOT = 0xA0A000000, 0xA0A020000
    for a, s in [(STOP, 0x1000), (STACK, 0x20000), (ANC, 0x4000), (FS_CTX, 0x10000),
                 (FS_SLOT, 0x1000), (0xA02E7E000, 0x4000)]:
        u_fs.mem_map(a, s)
    w32(u_fs, STOP, 0xD503201F)
    w64(u_fs, FS_SLOT, FS_CTX)
    fs_now_us = 1_000_000
    fs_l0_rc = 0
    fs_smp_q_drained = 1

    def h_fs(uc, pc, sz, _):
        nonlocal fs_now_us
        def ret(v=0):
            uc.reg_write(UC_ARM64_REG_X0, v & 0xFFFFFFFFFFFFFFFF)
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
        if pc == P_SYMS["live_ui_filmsim_context_slot"]: ret(FS_SLOT)
        elif pc == P_SYMS["v71r7_layer0_pool_suspend"]: ret(fs_l0_rc)
        elif pc == P_SYMS["v71r7_smp_quarantine_drained"]: ret(fs_smp_q_drained)
        elif pc == 0x40187B00:  # FS_SLEEP_MS
            fs_now_us += 1_000_000  # fast-forward past 2.5s cap so held/quarantined exits cleanly in ~3 sleeps
            ret(0)
        elif pc == P_SYMS["z8_fs_plat_time_us"]:
            ret(fs_now_us)
        elif pc == 0x4104D600:  # POOL_FREE
            ret(0)

    u_fs.hook_add(UC_HOOK_CODE, h_fs)
    u_fs.hook_add(UC_HOOK_MEM_INVALID, lambda uc, ac, ad, sz, val, _: (_ for _ in ()).throw(AssertionError(f"C6 MEM {ad:#x} pc={uc.reg_read(UC_ARM64_REG_PC):#x}")))

    def setup_fs(*, p0_ph=0, p0_blks=0, p0_eng=0, hung_dma=0, ext_ws_h=0, req_if=0, asset_rd=0, l0_ret=0):
        nonlocal fs_now_us, fs_l0_rc, fs_smp_q_drained
        fs_now_us = 1_000_000
        fs_l0_rc = l0_ret
        fs_smp_q_drained = 1
        u_fs.mem_write(ANC, bytes(64))
        w32(u_fs, ANC, 0x56373137)
        u_fs.mem_write(FS_CTX, bytes(FS_O["sizeof(struct filmsim_runtime_context)"]))
        w32(u_fs, FS_CTX + FS_O["offsetof(struct filmsim_runtime_context, magic)"], 0x46535231)
        w32(u_fs, FS_CTX + FS_O["offsetof(struct filmsim_runtime_context, size)"], FS_O["sizeof(struct filmsim_runtime_context)"])
        w32(u_fs, FS_CTX + FS_O["offsetof(struct filmsim_runtime_context, asset_readers)"], asset_rd)
        p0 = FS_CTX + FS_O["offsetof(struct filmsim_runtime_context, photo)"]
        w32(u_fs, p0 + FS_O["offsetof(struct z8_native_filmsim_photo, phase)"], p0_ph)
        w32(u_fs, p0 + FS_O["offsetof(struct z8_native_filmsim_photo, block_count)"], p0_blks)
        w32(u_fs, p0 + FS_O["offsetof(struct z8_native_filmsim_photo, active_engines)"], p0_eng)
        w32(u_fs, FS_CTX + FS_O["offsetof(struct filmsim_runtime_context, xm6.still_hung_dma)"], hung_dma)
        w64(u_fs, FS_CTX + FS_O["offsetof(struct filmsim_runtime_context, xm6.ext_ws_blk.handle)"], ext_ws_h)
        w32(u_fs, FS_CTX + FS_O["offsetof(struct filmsim_runtime_context, xm6.req_in_flight)"], req_if)

    # All drained -> 0
    setup_fs(l0_ret=0)
    rc_fs_0 = call_checked(u_fs, P_SYMS["filmsim_runtime_pool_suspend"], STOP, SP0)
    # Photo QUARANTINE with hung_dma=1 (so can_free_quar=0 -> b0=2) + Layer 0 busy (1<<4 = 0x10) -> 0x12
    setup_fs(p0_ph=7, p0_blks=2, hung_dma=1, l0_ret=1)
    rc_fs_q_l0b = call_checked(u_fs, P_SYMS["filmsim_runtime_pool_suspend"], STOP, SP0)
    # Photo active_engines=1 (b0=1) + arena held (asset_readers=1 -> 0x04) + ext_ws held (req_in_flight=1 -> 0x08) + Layer 0 quar (2<<4 = 0x20) -> 0x2d
    setup_fs(p0_ph=4, p0_blks=1, p0_eng=1, asset_rd=1, ext_ws_h=0xBEEF, req_if=1, l0_ret=2)
    rc_fs_all = call_checked(u_fs, P_SYMS["filmsim_runtime_pool_suspend"], STOP, SP0)
    record("C_issue2_pool_switch", "filmsim_runtime_pool_suspend_0_and_exact_residual_bitmasks",
           rc_fs_0 == 0 and rc_fs_q_l0b == 0x12 and rc_fs_all == 0x2D,
           f"drained={rc_fs_0:#x} quar_l0busy={rc_fs_q_l0b:#x} held_arena_extws_l0quar={rc_fs_all:#x}")


# =============================================================================
# GROUP D: Issue #3 Real-Binary Live Ticket & Shared Ready-Predicate Checks
# =============================================================================
def run_group_d() -> None:
    verify_elf_matches_main(PAYLOAD_ELF, P_INFO, [
        "live_try_encode", "live_status", "live_press_notify",
        "live_press_notify_cont", "live_closed_notify", "live_cont_can_accept",
    ])
    u = make_uc()
    STOP, STACK = 0x48000000, 0xA0D000000
    R, CS, TWIN_PG = 0xA0C000000, 0xA0C100000, 0xA1171B000
    for a, s in [(STOP, 0x1000), (STACK, 0x40000), (R, 0x10000), (CS, 0x10000), (TWIN_PG, 0x1000)]:
        u.mem_map(a, s)
    w32(u, STOP, 0xD503201F)
    SP0 = STACK + 0x38000

    all_now = set(P_ALL.get("now_us", []))
    sim_t = 10_000_000
    logs: list[tuple[int, int, int]] = []

    def h_d(uc, pc, sz, _):
        def ret(v=0):
            uc.reg_write(UC_ARM64_REG_X0, v & 0xFFFFFFFFFFFFFFFF)
            uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))
        if pc == P_SYMS["live_ui_engine_get"]: ret(R)
        elif pc in all_now: ret(sim_t)
        elif pc == P_SYMS["live_shutter_diag"]: ret(0)
        elif pc == 0x401CCDE4: ret(1)  # livephoto.wlm loaded
        elif pc == P_SYMS["rt_log"]:
            logs.append((uc.reg_read(UC_ARM64_REG_W2), uc.reg_read(UC_ARM64_REG_W3), uc.reg_read(UC_ARM64_REG_X4)))
            ret(0)

    u.hook_add(UC_HOOK_CODE, h_d)
    u.hook_add(UC_HOOK_MEM_INVALID, lambda uc, ac, ad, sz, val, _: (_ for _ in ()).throw(AssertionError(f"D MEM {ad:#x} pc={uc.reg_read(UC_ARM64_REG_PC):#x}")))

    TKT_SZ = RT_O["sizeof(struct live_ticket)"]
    JOB_SZ = RT_O["sizeof(struct live_cap_job)"]
    LIVE_READY, LIVE_BUSY, LIVE_PROG_SHIFT = 2, 4, 8

    def reset_d(cont: bool):
        nonlocal sim_t
        sim_t = 10_000_000
        logs.clear()
        u.mem_write(R, bytes(RT_O["sizeof(struct live_runtime)"]))
        u.mem_write(CS, bytes(RT_O["sizeof(struct live_cont_state)"]))
        u.mem_write(TWIN_PG, bytes(0x1000))
        w32(u, R + RT_O["offsetof(struct live_runtime, magic)"], 0x4C415231)
        w32(u, R + RT_O["offsetof(struct live_runtime, size)"], RT_O["sizeof(struct live_runtime)"])
        w32(u, R + RT_O["offsetof(struct live_runtime, requested)"], 1)
        w32(u, R + RT_O["offsetof(struct live_runtime, capture.phase)"], 2)  # LA_READY
        w32(u, R + RT_O["offsetof(struct live_runtime, capture.requested)"], 1)
        w32(u, R + RT_O["offsetof(struct live_runtime, card_epoch)"], 5)
        w32(u, R + RT_O["offsetof(struct live_runtime, ch2_pad)"], 12)
        if cont:
            w64(u, R + RT_O["offsetof(struct live_runtime, cont)"], CS)
            w32(u, CS + RT_O["offsetof(struct live_cont_state, magic)"], 0x32434D4C)
            w32(u, CS + RT_O["offsetof(struct live_cont_state, runtime_mode)"], 0)
            w32(u, CS + RT_O["offsetof(struct live_cont_state, active_tier)"], 1)
            w32(u, CS + RT_O["offsetof(struct live_cont_state, ring_warm)"], 1)
            w32(u, CS + RT_O["offsetof(struct live_cont_state, ring_headroom_bytes)"], 8 * 1024 * 1024)
            w32(u, CS + RT_O["offsetof(struct live_cont_state, ring_slot_headroom)"], 200)

    def write_tkt(base: int, idx: int, *, desc: int, gen: int, size: int, success_us: int,
                  open_v: int, success: int, closed: int, path: bytes) -> int:
        a = base + idx * TKT_SZ
        u.mem_write(a, bytes(TKT_SZ))
        w64(u, a + RT_O["offsetof(struct live_ticket, descriptor)"], desc)
        w64(u, a + RT_O["offsetof(struct live_ticket, generation)"], gen)
        w64(u, a + RT_O["offsetof(struct live_ticket, size)"], size)
        w64(u, a + RT_O["offsetof(struct live_ticket, success_us)"], success_us)
        w32(u, a + RT_O["offsetof(struct live_ticket, card_epoch)"], 5)
        w32(u, a + RT_O["offsetof(struct live_ticket, open)"], open_v)
        w32(u, a + RT_O["offsetof(struct live_ticket, success)"], success)
        w32(u, a + RT_O["offsetof(struct live_ticket, closed)"], closed)
        u.mem_write(a + RT_O["offsetof(struct live_ticket, path)"], path + b"\x00")
        return a

    def write_job(idx: int, *, state: int, seq_id: int, floor: int, ready_since: int) -> int:
        a = CS + RT_O["offsetof(struct live_cont_state, jobs)"] + idx * JOB_SZ
        u.mem_write(a, bytes(JOB_SZ))
        w32(u, a + RT_O["offsetof(struct live_cap_job, state)"], state)
        w32(u, a + RT_O["offsetof(struct live_cap_job, seq_id)"], seq_id)
        w64(u, a + RT_O["offsetof(struct live_cap_job, press_us)"], ready_since - 1_500_000)
        w64(u, a + RT_O["offsetof(struct live_cap_job, ready_since_us)"], ready_since)
        w32(u, a + RT_O["offsetof(struct live_cap_job, ticket_floor)"], floor)
        return a

    # --- D1: legacy_missing_CLOSE (>15 s -> job=4, open=0, LIVE_BUSY=0, log=0x544f) ---
    reset_d(cont=False)
    w32(u, R + RT_O["offsetof(struct live_runtime, capture.phase)"], 4)  # LA_FROZEN
    w32(u, R + RT_O["offsetof(struct live_runtime, stream.job)"], 2)
    w32(u, R + RT_O["offsetof(struct live_runtime, audio_phase)"], 2)
    w64(u, R + RT_O["offsetof(struct live_runtime, capture.press_us)"], 100_000_000)
    w32(u, R + RT_O["offsetof(struct live_runtime, press_ticket_floor)"], 9)
    t_leg = write_tkt(R + RT_O["offsetof(struct live_runtime, tickets)"], 0,
                      desc=0xA049D55B0, gen=10, size=4_000_000, success_us=0,
                      open_v=1, success=0, closed=0, path=b"DSC_0010.JPG")
    sim_t = 114_999_999
    call_checked(u, P_SYMS["live_try_encode"], STOP, SP0, R)
    st_pre = call_checked(u, P_SYMS["live_status"], STOP, SP0)
    ok_pre = (r32(u, R + RT_O["offsetof(struct live_runtime, stream.job)"]) == 2
              and r32(u, t_leg + RT_O["offsetof(struct live_ticket, open)"]) == 1
              and (st_pre & LIVE_BUSY) != 0 and logs == [])
    sim_t = 115_000_001
    call_checked(u, P_SYMS["live_try_encode"], STOP, SP0, R)
    st_post = call_checked(u, P_SYMS["live_status"], STOP, SP0)
    record("D_issue3_live_tickets_and_ready", "legacy_missing_CLOSE_15s_timeout",
           ok_pre
           and r32(u, R + RT_O["offsetof(struct live_runtime, stream.job)"]) == 4
           and r32(u, t_leg + RT_O["offsetof(struct live_ticket, open)"]) == 0
           and (st_post & LIVE_BUSY) == 0
           and any(e[1] == 0x544F for e in logs),
           f"pre_ok={ok_pre} job={r32(u, R + RT_O['offsetof(struct live_runtime, stream.job)'])} "
           f"open={r32(u, t_leg + RT_O['offsetof(struct live_ticket, open)'])} st_post={st_post:#x} logs={logs}")

    # --- D2: legacy_closed_zero_size (>4 s -> job=4, open=0, LIVE_BUSY=0, log=0x544f) ---
    reset_d(cont=False)
    w32(u, R + RT_O["offsetof(struct live_runtime, capture.phase)"], 4)  # LA_FROZEN
    w32(u, R + RT_O["offsetof(struct live_runtime, stream.job)"], 2)
    w32(u, R + RT_O["offsetof(struct live_runtime, audio_phase)"], 2)
    w64(u, R + RT_O["offsetof(struct live_runtime, capture.press_us)"], 100_000_000)
    w32(u, R + RT_O["offsetof(struct live_runtime, press_ticket_floor)"], 9)
    t_zero = write_tkt(R + RT_O["offsetof(struct live_runtime, tickets)"], 0,
                       desc=0xA049D55B0, gen=10, size=0, success_us=100_500_000,
                       open_v=1, success=0, closed=1, path=b"DSC_0011.JPG")
    sim_t = 103_999_999
    call_checked(u, P_SYMS["live_try_encode"], STOP, SP0, R)
    st_zpre = call_checked(u, P_SYMS["live_status"], STOP, SP0)
    ok_zpre = (r32(u, R + RT_O["offsetof(struct live_runtime, stream.job)"]) == 2
               and r32(u, t_zero + RT_O["offsetof(struct live_ticket, open)"]) == 1
               and (st_zpre & LIVE_BUSY) != 0 and logs == [])
    sim_t = 104_000_001
    call_checked(u, P_SYMS["live_try_encode"], STOP, SP0, R)
    st_zpost = call_checked(u, P_SYMS["live_status"], STOP, SP0)
    record("D_issue3_live_tickets_and_ready", "legacy_closed_zero_size_4s_timeout",
           ok_zpre
           and r32(u, R + RT_O["offsetof(struct live_runtime, stream.job)"]) == 4
           and r32(u, t_zero + RT_O["offsetof(struct live_ticket, open)"]) == 0
           and (st_zpost & LIVE_BUSY) == 0
           and any(e[1] == 0x544F for e in logs),
           f"pre_ok={ok_zpre} job={r32(u, R + RT_O['offsetof(struct live_runtime, stream.job)'])} "
           f"open={r32(u, t_zero + RT_O['offsetof(struct live_ticket, open)'])} st_post={st_zpost:#x} logs={logs}")

    # --- D3: cont_missing_CLOSE_no_domino_kill ---
    reset_d(cont=True)
    ext_base = CS + RT_O["offsetof(struct live_cont_state, ext_tickets)"]
    j1 = write_job(0, state=2, seq_id=1, floor=9, ready_since=200_000_000)
    j2 = write_job(1, state=2, seq_id=2, floor=10, ready_since=201_000_000)
    t1 = write_tkt(ext_base, 0, desc=0xA049D55B0, gen=10, size=4_000_000, success_us=0,
                   open_v=1, success=0, closed=0, path=b"DSC_0021.JPG")
    t2 = write_tkt(ext_base, 1, desc=0xA049D7778, gen=11, size=4_200_000, success_us=201_200_000,
                   open_v=1, success=1, closed=1, path=b"DSC_0022.JPG")
    sim_t = 212_000_001  # > 12 s for Job 1
    rc_j1 = call_checked(u, P_SYMS["live_try_encode"], STOP, SP0, R)
    j1_freed_ok = (rc_j1 == 1
                   and r32(u, j1 + RT_O["offsetof(struct live_cap_job, state)"]) == 0
                   and r32(u, t1 + RT_O["offsetof(struct live_ticket, open)"]) == 0
                   and any(e[1] == 0x544F and e[2] == 1 for e in logs))
    logs.clear()
    call_checked(u, P_SYMS["live_try_encode"], STOP, SP0, R)
    record("D_issue3_live_tickets_and_ready", "cont_missing_CLOSE_no_domino_kill",
           j1_freed_ok
           and r32(u, t2 + RT_O["offsetof(struct live_ticket, open)"]) == 0
           and any(e[1] == 0x50494E and e[2] == 2 for e in logs),
           f"j1_ok={j1_freed_ok} t2_open={r32(u, t2 + RT_O['offsetof(struct live_ticket, open)'])} j2_logs={logs}")

    # --- D4: cont_late_close_11_5s_grace_not_killed ---
    reset_d(cont=True)
    j1 = write_job(0, state=2, seq_id=5, floor=19, ready_since=300_000_000)
    t1 = write_tkt(ext_base, 0, desc=0xA049D55B0, gen=20, size=4_500_000, success_us=0,
                   open_v=1, success=0, closed=0, path=b"DSC_0030.JPG")
    # Closes late at 11.5 s (t = 311,500,000) with success==0
    sim_t = 311_500_000
    call_checked(u, P_SYMS["live_closed_notify"], STOP, SP0, 0xA049D55B0)
    # At 12.1 s (t = 312,100,000): past 12 s ready_since, MUST NOT be killed due to 1.5 s grace!
    sim_t = 312_100_000
    rc_121 = call_checked(u, P_SYMS["live_try_encode"], STOP, SP0, R)
    survived_121 = (rc_121 == 1
                    and r32(u, t1 + RT_O["offsetof(struct live_ticket, open)"]) == 1
                    and r32(u, j1 + RT_O["offsetof(struct live_cap_job, state)"]) == 2
                    and logs == [])
    # At 13.0 s (t = 313,000,000, exactly 1.5 s after close): MUST BE ACCEPTED!
    sim_t = 313_000_000
    call_checked(u, P_SYMS["live_try_encode"], STOP, SP0, R)
    record("D_issue3_live_tickets_and_ready", "cont_late_close_11_5s_grace_not_killed_accepted_at_13s",
           survived_121
           and r32(u, t1 + RT_O["offsetof(struct live_ticket, open)"]) == 0
           and any(e[1] == 0x50494E and e[2] == 5 for e in logs),
           f"survived_12_1s={survived_121} t1_open={r32(u, t1 + RT_O['offsetof(struct live_ticket, open)'])} logs={logs}")

    # --- D5: live_status_matches_admission (1-to-1 with live_press_notify / live_press_notify_cont) ---
    # First confirm healthy baseline: LIVE_READY==1, progress==12, live_press_notify ADMITS press!
    reset_d(cont=True)
    st_ok = call_checked(u, P_SYMS["live_status"], STOP, SP0)
    sim_t = 400_000_000
    call_checked(u, P_SYMS["live_press_notify"], STOP, SP0)
    record("D_issue3_live_tickets_and_ready", "live_status_healthy_baseline_admits_press",
           (st_ok & LIVE_READY) != 0 and ((st_ok >> LIVE_PROG_SHIFT) & 15) == 12
           and r32(u, CS + RT_O["offsetof(struct live_cont_state, press_tail)"]) == 1
           and r64(u, R + RT_O["offsetof(struct live_runtime, stream.ignored_presses)"]) == 0,
           f"st={st_ok:#x} press_tail={r32(u, CS + RT_O['offsetof(struct live_cont_state, press_tail)'])}")

    # Now check all 8 non-ready conditions: LIVE_READY==0, prog<=11 (and ==0 for crumb_pad/standby_pause/power_abort),
    # AND live_press_notify REJECTS (ignored_presses==1, press_tail==0, press_mailbox==0)!
    cases = [
        ("ring_warm_0",           lambda: w32(u, CS + RT_O["offsetof(struct live_cont_state, ring_warm)"], 0), False),
        ("crumb_pad_1",           lambda: w32(u, R + RT_O["offsetof(struct live_runtime, crumb_pad)"], 1), True),
        ("crumb_pad_2",           lambda: w32(u, R + RT_O["offsetof(struct live_runtime, crumb_pad)"], 2), True),
        ("crumb_pad_3",           lambda: w32(u, R + RT_O["offsetof(struct live_runtime, crumb_pad)"], 3), True),
        ("standby_pause_1",       lambda: w32(u, R + RT_O["offsetof(struct live_runtime, standby_pause)"], 1), True),
        ("power_abort_1",         lambda: w32(u, CS + RT_O["offsetof(struct live_cont_state, power_abort)"], 1), True),
        ("runtime_mode_1",        lambda: w32(u, CS + RT_O["offsetof(struct live_cont_state, runtime_mode)"], 1), False),
        ("headroom_lt_3_5M",      lambda: w32(u, CS + RT_O["offsetof(struct live_cont_state, ring_headroom_bytes)"], 3_584 * 1024 - 1), False),
        ("slot_headroom_lt_60",   lambda: w32(u, CS + RT_O["offsetof(struct live_cont_state, ring_slot_headroom)"], 59), False),
        ("all_4_jobs_full",       lambda: [write_job(i, state=2, seq_id=i + 1, floor=1, ready_since=100) for i in range(4)], False),
    ]
    for cname, mutator, expect_prog0 in cases:
        reset_d(cont=True)
        mutator()
        st = call_checked(u, P_SYMS["live_status"], STOP, SP0)
        prog = (st >> LIVE_PROG_SHIFT) & 15
        sim_t = 400_000_000
        call_checked(u, P_SYMS["live_press_notify"], STOP, SP0)
        ign = r64(u, R + RT_O["offsetof(struct live_runtime, stream.ignored_presses)"])
        ptail = r32(u, CS + RT_O["offsetof(struct live_cont_state, press_tail)"])
        mbox = r64(u, R + RT_O["offsetof(struct live_runtime, capture.press_mailbox)"])
        prog_ok = (prog == 0) if expect_prog0 else (prog <= 11)
        record("D_issue3_live_tickets_and_ready", f"live_status_matches_admission_{cname}",
               (st & LIVE_READY) == 0 and prog_ok and ign == 1 and ptail == 0 and mbox == 0,
               f"st={st:#x} prog={prog} ign={ign} ptail={ptail} mbox={mbox}")


def main() -> None:
    run_group_a()
    run_group_b()
    run_group_c()
    run_group_d()

    by_group: dict[str, int] = {}
    for c in checks:
        by_group[c["group"]] = by_group.get(c["group"], 0) + 1

    report = {
        "suite": "v71r7_r17_fixes_arm64_final_main",
        "passed": True,
        "main_sha256": MAIN_SHA,
        "payload_elf_sha256": PAYLOAD_SHA,
        "pb_elf_sha256": PB_SHA,
        "executed_directly_from_final_main": True,
        "abi_x19_x29_sp_verified_every_call": True,
        "checks_passed": len(checks),
        "checks_total": len(checks),
        "checks_by_group": by_group,
        "symbols_verified": {
            "pb_output_initialize_global": hex(PB_SYMS["pb_output_initialize_global"]),
            "pb_output_valid": hex(PB_SYMS["pb_output_valid"]),
            "pb_system_notify": hex(PB_SYMS["pb_system_notify"]),
            "filmsim_wysiwyg_is_still_capturing": hex(P_SYMS["filmsim_wysiwyg_is_still_capturing"]),
            "z8_nfsp_class24_busy": hex(P_SYMS["z8_nfsp_class24_busy"]),
            "z8_nfsp_cancel_pool": hex(P_SYMS["z8_nfsp_cancel_pool"]),
            "z8_nfsp_reclaim_cancelled": hex(P_SYMS["z8_nfsp_reclaim_cancelled"]),
            "z8_nfsp_engine_begin_ex": hex(P_SYMS["z8_nfsp_engine_begin_ex"]),
            "v71r7_lut_apply_still_nv16_oop": hex(P_SYMS["v71r7_lut_apply_still_nv16_oop"]),
            "v71r7_lut_apply_still_nv16": hex(P_SYMS["v71r7_lut_apply_still_nv16"]),
            "v71r7_layer0_pool_suspend": hex(P_SYMS["v71r7_layer0_pool_suspend"]),
            "filmsim_runtime_pool_suspend": hex(P_SYMS["filmsim_runtime_pool_suspend"]),
            "v71r7_power_sync_hook_c": hex(P_SYMS["v71r7_power_sync_hook_c"]),
            "live_runtime_power_off_sync": hex(P_SYMS["live_runtime_power_off_sync"]),
            "live_runtime_standby_resume": hex(P_SYMS["live_runtime_standby_resume"]),
            "live_ui_system_dispatch": hex(P_SYMS["live_ui_system_dispatch"]),
            "flag_step": hex(P_SYMS["flag_step"]),
            "live_status": hex(P_SYMS["live_status"]),
            "live_press_notify": hex(P_SYMS["live_press_notify"]),
            "live_press_notify_cont": hex(P_SYMS["live_press_notify_cont"]),
            "ticket_lock": hex(P_SYMS["ticket_lock"]),
            "live_closed_notify": hex(P_SYMS["live_closed_notify"]),
            "live_try_encode": hex(P_SYMS["live_try_encode"]),
        },
        "details": checks,
    }
    OUT.write_text(json.dumps(report, indent=2) + "\n")
    print("V71.7-r17 FIXES ARM64 UNICORN PASS:", json.dumps({
        "passed": True,
        "main_sha256": MAIN_SHA,
        "checks_passed": len(checks),
        "checks_total": len(checks),
        "checks_by_group": by_group,
    }))


if __name__ == "__main__":
    main()
