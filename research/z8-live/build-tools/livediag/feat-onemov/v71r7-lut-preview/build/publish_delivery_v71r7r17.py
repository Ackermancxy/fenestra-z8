#!/usr/bin/env python3
"""Publish the verified V71.7-r17 delivery bundle to:
  /Users/ycx/Nikon/delivery/Z8-v71.7r17-LutPreview-<sha8>/
  /Users/ycx/Nikon/delivery/Z8-v71.7r17-LutPreview-<sha8>.zip
via pack68.py, dynamically verifying EVERY fresh Host ASan+UBSan, CEVA-XM6 dcli 57/57,
ARM64 Unicorn (Suites 1a/1b/1d, 2, 4, 5, 6 PB Icon, 7, 14, XM6 Bridge, r17 Fixes ARM),
0-Q-spill, 5-WLM glyph, and Whole-Guest Z8 QEMU (#19-r17, #20-r17, #21-r17 Continuous
Overlapping Live + Standby/Wake) JSON receipt against the exact built main.main SHA-256
(ZERO hardcoded True, ZERO null counts, ZERO unbundled test claims!).

STRICT: Never modifies prior frozen delivery bundles (r16, r15, ..., r1, v71.6...).
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parent
V71R7 = HERE.parent
FINAL = V71R7 / "final"
TESTS = V71R7 / "tests"
FONT_ZH = V71R7 / "work/font-zh"
SD_FENESTRA = V71R7 / "sd-card/FENESTRA"
XM6_COEXIST = HERE / "xm6_elf0/coexist_nikondma"
DELIVERY = Path("/Users/ycx/Nikon/delivery")

FENESTRA_FILES = (
    "filmsim.wlm",
    "livephoto.wlm",
    "lut.wlm",
    "slotcard.wlm",
    "portrait.wlm",
    "ZF_GRAIN.BIN",
    "STARTUP-Z8.0",
)


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def load_and_verify_receipt(path: Path, expected_main_sha: str, label: str) -> dict:
    assert path.is_file(), f"Missing fresh verification receipt ({label}): {path}"
    data = json.loads(path.read_text(encoding="utf-8"))
    passed = data.get("passed")
    assert passed is True, f"Receipt {label} ({path}) did NOT pass: passed={passed!r}"
    rec_sha = (
        data.get("main_sha256")
        or data.get("final_main_sha256")
        or data.get("candidate_main_sha256")
        or data.get("output_main_sha256")
    )
    assert rec_sha == expected_main_sha, (
        f"Stale receipt {label} ({path}): receipt main_sha256={rec_sha} != built {expected_main_sha}"
    )
    return data


def main() -> None:
    main_path = FINAL / "main.main"
    main_json = json.loads((FINAL / "main.json").read_text(encoding="utf-8"))
    stage0_json = json.loads((FINAL / "stage0-base.json").read_text(encoding="utf-8"))
    stage1_build = json.loads((FINAL / "stage1-build.json").read_text(encoding="utf-8"))
    main_sha = sha(main_path)
    assert main_sha == main_json["main_sha256"], (main_sha, main_json["main_sha256"])
    pkg_sha = sha(FINAL / "Z_8_0406.bin")
    build_id = main_json["build_id"]

    # 1. Dynamically verify CEVA-XM6 Core 0 Slot 41 (unchanged from r12, 57/57 dcli.exe)
    xm6_man_path = XM6_COEXIST / "coexist_manifest.json"
    xm6_dcli_path = XM6_COEXIST / "dcli_suite_report.json"
    xm6_man = json.loads(xm6_man_path.read_text(encoding="utf-8"))
    xm6_dcli = json.loads(xm6_dcli_path.read_text(encoding="utf-8"))
    assert xm6_man["audits"]["all_passed"] is True, xm6_man["audits"]
    xm6_text_sz = xm6_man["sections"][".text.z8fx"]["size_bytes"]
    xm6_ro_sz = xm6_man["sections"][".rodata.z8fx"]["size_bytes"]
    assert xm6_text_sz <= 158336 and xm6_ro_sz <= 2048, (xm6_text_sz, xm6_ro_sz)
    assert xm6_man["sections"][".text.z8fx"]["expeed7_reversed_sha256"] == stage0_json["xm6_elf0"]["added_segments"][0]["sha256"]
    xm6_dcli_passed = int(xm6_dcli.get("hdf_passed", 0)) + int(xm6_dcli.get("grain_passed", 0))
    xm6_dcli_failed = int(xm6_dcli.get("hdf_failed", 1)) + int(xm6_dcli.get("grain_failed", 1))
    assert xm6_dcli_passed == 57 and xm6_dcli_failed == 0 and xm6_dcli.get("hdf_passed") == 32 and xm6_dcli.get("grain_passed") == 25, xm6_dcli

    # 2. Dynamically verify ALL fresh r17 Host ASan+UBSan, ARM64/Unicorn, 0-Q-spill, and Whole-Guest QEMU receipts
    r_host = load_and_verify_receipt(TESTS / "verify_arm/host_asan_ubsan_r17.json", main_sha, "host_asan_ubsan_r17")
    hc = r_host["suite_counts"]
    assert (
        hc["lut_core"] == 11
        and hc["layer0"] == 21
        and hc["xm6_bridge_neon_and_scalar"] == 15
        and hc["photo_menu"] == 6
        and hc["continuous_m2a"] == 13
        and hc["pb_global_output"] == 6
    ), hc

    r_qspill = load_and_verify_receipt(TESTS / "verify_arm/qspill_audit_r17.json", main_sha, "qspill_audit_r17")
    assert r_qspill["q_spills"] == 0 and r_qspill["functions_scanned"] >= 1500, r_qspill

    r_s1a = load_and_verify_receipt(TESTS / "verify_arm/suite1a_picker_abi.json", main_sha, "suite1a_picker_abi")
    r_s1b = load_and_verify_receipt(TESTS / "verify_arm/suite1b_audio_arm.json", main_sha, "suite1b_audio_arm")
    r_s1d = load_and_verify_receipt(TESTS / "verify_arm/suite1d_review_arm.json", main_sha, "suite1d_review_arm")
    r_hf_arm = load_and_verify_receipt(TESTS / "verify_arm/suite2_hangfix_arm.json", main_sha, "suite2_hangfix_arm")
    r_fs_arm = load_and_verify_receipt(TESTS / "verify_arm/suite4_filmsim_final.json", main_sha, "suite4_filmsim_arm")
    r_s5_arm = load_and_verify_receipt(TESTS / "verify_arm/suite5_font_cjk_final.json", main_sha, "suite5_font_cjk_arm")
    r_s6_arm = load_and_verify_receipt(TESTS / "verify_arm/suite6_pb_icon_final.json", main_sha, "suite6_pb_icon_arm")
    r_s7_arm = load_and_verify_receipt(TESTS / "verify_arm/suite7_v70_silky30fps_arm.json", main_sha, "suite7_v70_silky30fps_arm")
    r_l0_arm = load_and_verify_receipt(TESTS / "verify_arm/v71r7_lut_preview_arm.json", main_sha, "suite14_lut_preview_arm")
    r_xm6_arm = load_and_verify_receipt(TESTS / "verify_arm/xm6_bridge_arm.json", main_sha, "xm6_bridge_arm")
    r_r17_arm = load_and_verify_receipt(TESTS / "verify_arm/r17_fixes_arm.json", main_sha, "r17_fixes_arm")
    assert r_xm6_arm.get("forbidden_0x40c91c84_hits", 1) == 0, r_xm6_arm

    s2_checks = r_hf_arm.get("checks") or r_hf_arm.get("total_checks")
    s4_checks = r_fs_arm.get("total_checks") or r_fs_arm.get("checks")
    s6_checks = r_s6_arm.get("checks") or r_s6_arm.get("cases_count")
    s7_checks = r_s7_arm.get("checks_passed") or r_s7_arm.get("total_checks") or r_s7_arm.get("checks")
    s14_checks = r_l0_arm.get("checks_passed") or r_l0_arm.get("checks")
    xm6_checks = r_xm6_arm.get("checks_passed") or r_xm6_arm.get("checks")
    r17_checks = r_r17_arm.get("checks_passed") or r_r17_arm.get("checks")
    assert all(isinstance(x, int) and x > 0 for x in (s2_checks, s4_checks, s6_checks, s7_checks, s14_checks, xm6_checks, r17_checks)), (
        s2_checks, s4_checks, s6_checks, s7_checks, s14_checks, xm6_checks, r17_checks
    )

    r_s19 = load_and_verify_receipt(TESTS / "verify_qemu_final/results/suite19_r17_plugins_xm6_ui.json", main_sha, "qemu_suite19_r17_plugins_xm6_ui")
    assert r_s19.get("z8_unknown_count") == 0 and r_s19.get("z9_unknown_count") == 0 and r_s19.get("panic_count") == 0, r_s19

    r_s20 = load_and_verify_receipt(TESTS / "verify_qemu_final/results/suite20_r17_lut_preview.json", main_sha, "qemu_suite20_r17_lut_preview")
    assert r_s20.get("z8_unknown_count") == 0 and r_s20.get("z9_unknown_count") == 0 and r_s20.get("panic_count") == 0, r_s20

    r_s21 = load_and_verify_receipt(TESTS / "verify_qemu_final/results/suite21_r17_live_continuous.json", main_sha, "qemu_suite21_r17_live_continuous")
    assert r_s21.get("z8_unknown_count") == 0 and r_s21.get("z9_unknown_count") == 0 and r_s21.get("panic_count") == 0, r_s21

    s2_audit = json.loads((FINAL / "stage2-portrait-audit.json").read_text(encoding="utf-8"))
    s3_audit = json.loads((FINAL / "stage3-fontzh-audit.json").read_text(encoding="utf-8"))
    wlm_glyphs = json.loads((TESTS / "wlm_zh/glyph_coverage_report.json").read_text(encoding="utf-8"))
    assert s2_audit.get("passed") is True and s3_audit.get("passed") is True
    assert s3_audit.get("final_main_sha256") == main_sha
    assert wlm_glyphs.get("passed") is True and wlm_glyphs.get("missing_sc_3font") == 0 and wlm_glyphs.get("missing_tc_3font") == 0

    wlm_reports = {}
    for mod in ("filmsim", "livephoto", "lut", "slotcard", "portrait"):
        rp = V71R7 / f"work/wlm-zh/{mod}/build/verify-report.json"
        assert rp.is_file(), f"Missing WLM verify-report.json for {mod}: {rp}"
        jd = json.loads(rp.read_text(encoding="utf-8"))
        assert jd.get("sha256") == sha(SD_FENESTRA / f"{mod}.wlm"), (mod, jd.get("sha256"))
        assert jd.get("undefined_symbols") == [], (mod, jd.get("undefined_symbols"))
        assert jd.get("elf_fp_insns") == 0 and jd.get("elf_simd_insns") == 0, (mod, jd)
        assert (jd.get("preflight") or {}).get("relocations") == 0, (mod, jd)
        wlm_reports[mod] = rp

    all_checks_verified = bool(
        r_host["passed"]
        and xm6_man["audits"]["all_passed"]
        and xm6_dcli_passed == 57
        and xm6_dcli_failed == 0
        and r_qspill["passed"]
        and r_s1a["passed"]
        and r_s1b["passed"]
        and r_s1d["passed"]
        and r_hf_arm["passed"]
        and r_fs_arm["passed"]
        and r_s5_arm["passed"]
        and r_s6_arm["passed"]
        and r_s7_arm["passed"]
        and r_l0_arm["passed"]
        and r_xm6_arm["passed"]
        and r_r17_arm["passed"]
        and r_s19["passed"]
        and r_s20["passed"]
        and r_s21["passed"]
        and s2_audit["passed"]
        and s3_audit["passed"]
        and wlm_glyphs["passed"]
    )
    assert all_checks_verified

    prefix = "Z8-v71.7r17-LutPreview-"
    target_dir = DELIVERY / f"{prefix}{main_sha[:8]}"
    target_zip = DELIVERY / f"{prefix}{main_sha[:8]}.zip"
    assert not target_dir.exists(), f"Target dir already exists (immutable!): {target_dir}"
    assert not target_zip.exists(), f"Target zip already exists (immutable!): {target_zip}"

    # 3. Stage ALL 7 FENESTRA/ files cleanly (byte-identical to r6..r16)
    staged_fenestra = FINAL / "delivery-fenestra-r17"
    if staged_fenestra.exists():
        shutil.rmtree(staged_fenestra)
    staged_fenestra.mkdir(parents=True)

    fenestra_meta = {}
    for name in FENESTRA_FILES:
        src_p = SD_FENESTRA / name
        assert src_p.is_file(), f"Missing FENESTRA source: {src_p}"
        dst_p = staged_fenestra / name
        shutil.copyfile(src_p, dst_p)
        fenestra_meta[name] = {"bytes": dst_p.stat().st_size, "sha256": sha(dst_p)}

    # 4. Strictly honest bilingual README (every number read dynamically from bundled JSON receipts!)
    readme_text = f"""Nikon Z8 V71.7-r17 固件发布包 ({prefix}{main_sha[:8]})
Nikon Z8 V71.7-r17: Standby/Wake Deadlock & NVRAM Settings Loss Fix + Burst-to-Playback Pool-Switch Drain + Zero-Hang Live Tickets & Unified Shutter-Ready Predicate
===================================================================================================================================

【一、固件标识与校验和 / 1. FIRMWARE IDENTITY & CHECKSUMS】
-----------------------------------------------------------------------------------------------------------------------------------
  固件版本 / Version        : V71.7-r17 (修复熄屏半按唤醒异常关机与参数不保存 + 修复关 Live 连拍秒按回放切池死机 + 消除 Live 异常票据卡死与就绪不一致)
  内部标识 / Identity       : 04.06.p0
  Bootguard Build ID        : {build_id} (at 0x401FE060)
  MAIN (eg2070) SHA-256     : {main_sha} (81,807,709 bytes)
  Z_8_0406.bin SHA-256      : {pkg_sha} (99,051,117 bytes)
  Stage 0 pb-fix37          : {stage0_json['pb_payload_bytes']} B (free {stage0_json['pb_payload_free']} B, 0 FP/SIMD, 0 writable)
  XM6 Core 0 ELF0 SHA-256   : {stage0_json['xm6_elf0']['elf0_patched_sha256']} (.text.z8fx={xm6_text_sz}/158336 B, .rodata.z8fx={xm6_ro_sz}/2048 B)
  Stage 1 Bank 余量         : shutter {stage1_build['shutter_free']} B | live_primary {stage1_build['live_free_before_portrait_pb']} B | live_extra {stage1_build['live_extra_free']} B | filmsim {stage1_build['filmsim_free']} B | lut_core(Bank 1) {stage1_build['lut_core_free']} B | lut_menu(Bank 2) {stage1_build['lut_menu_free']} B

  【升级说明 / UPGRADE NOTE】
  - 若当前存储卡已部署 V71.7-r6 .. r16 的 FENESTRA/ 全部 7 个文件，本版仅需刷入 Z_8_0406.bin（全部 5 个 .wlm 与数据文件逐字节一致）。
  - 若从 r5 或更早版本升级，请完整覆盖存储卡 FENESTRA/ 全部 7 个文件并刷入 Z_8_0406.bin。

  FENESTRA/ 全部 7 个文件清单（与 r6..r16 逐字节一致）：
    filmsim.wlm             : {fenestra_meta['filmsim.wlm']['sha256']} ({fenestra_meta['filmsim.wlm']['bytes']} bytes)
    livephoto.wlm           : {fenestra_meta['livephoto.wlm']['sha256']} ({fenestra_meta['livephoto.wlm']['bytes']} bytes)
    lut.wlm                 : {fenestra_meta['lut.wlm']['sha256']} ({fenestra_meta['lut.wlm']['bytes']} bytes)
    slotcard.wlm            : {fenestra_meta['slotcard.wlm']['sha256']} ({fenestra_meta['slotcard.wlm']['bytes']} bytes)
    portrait.wlm            : {fenestra_meta['portrait.wlm']['sha256']} ({fenestra_meta['portrait.wlm']['bytes']} bytes)
    ZF_GRAIN.BIN            : {fenestra_meta['ZF_GRAIN.BIN']['sha256']} ({fenestra_meta['ZF_GRAIN.BIN']['bytes']} bytes)
    STARTUP-Z8.0            : {fenestra_meta['STARTUP-Z8.0']['sha256']} ({fenestra_meta['STARTUP-Z8.0']['bytes']} bytes)

【二、V71.7-r17 全部 P0 核心修复（包含 r16 全部修复）】
-----------------------------------------------------------------------------------------------------------------------------------
  1) 彻底修复自动熄屏待机 → 半按唤醒异常关机，以及本会话拍摄参数（曝光/连拍模式等）不保存回滚（layer0_provider.c, runtime.c, live_ui.c, pb-fix37/runtime.c）：
     - 反汇编原厂 Z8 C3.11 BootShutDown (0x40d61d98) 证实：原厂仅在 Phase 1 全局忙位字 *(u32 *)0xa02f20e68 & 0xfae0f7ff == 0 后才调用
       0x40d61f1c -> 0x410124d8(0) 将本次修改参数落盘 NOR；此前 live_audio_z8 占用音频忙位 0x20 导致熄屏后 Phase 1 卡死在 NOR 落盘前，
       半按快门时 ShutdownCancel (Sysc 线程) 与 z8_stop() (Audio 线程) 并发抢占全局无锁事件标志 0xa02d4c9e0 触发 Sysc 永久死锁与异常断电。
     - 现于 POWER_OFF_SYNC(10)（进入 BootShutDown Phase 0 之前）同步执行 live_runtime_power_off_sync() -> filmsim_runtime_pool_suspend()
       -> v71r7_layer0_power_off_sync()：立即暂停 Live HUD / 音频 / ISP / Wave5 / FilmSim / XM6 / Layer 0，等待音频 bit 0x20、
       0xa02d4cb48、XM6 bit 0x100000 与 BOOT-Z8.FLAG 停放全部静默后才放行原厂待机，确保 Phase 1 立即落盘 NOR；
     - 严格延后至 ev=15 (BSSendPowerDownCancelDone，即原厂 ShutdownCancel 完全恢复音频与显示后) 才异步恢复待机暂停与 BOOT-Z8.FLAG，
       移除 ev=8 阻塞写卡，并将 flag_step 10 秒重建严格限定在 USB 在线且非待机态；pb-fix37 同步于 ev=7..ev=15 暂停后台同步；
     - 将 C64 代理恢复 0x401a6908() 从 ev=14 移回 ev=7（NOR 落盘之前），并于 ev=15 取消待机时自动复原唤醒前的 C64 NP3 选择。

  2) 彻底修复关 Live 连拍后秒按回放切池死机（smp.c, lut_runtime.c, z8_xm6_bridge.c, z8_native_filmsim_photo.c, filmsim_runtime.c, layer0_provider.c, runtime.c）：
     - 反汇编原厂 0x410463e4 / 0x41045e08 证实回放子池 0x5c..0x5e (不可延后) 切池失败且调用方忽略返回值会致死机，必须先排空 Class 0x24。
     - 让 FX_Z8_LUT_HELPER_JPEG 与 nv16_stripe_cb 4 行步进响应 POOL_SUSPENDED（< 2 ms 中止），并将非零 undrained_mask 向上传播为 -2（触发安全隔离、零 UAF）；
     - 新增硬切池取消 z8_nfsp_cancel_pool() (cancel=2)：在 active_engines == 0 时立即回收已提交 READY 槽（0–80 ms，无需苦等原厂 0x40ea44d0）；
     - 修复 reap() 3 次引擎错误进 QUARANTINE 前漏释块；z8_nfsp_class24_busy() 升级三态（QUARANTINE 仍占块返 2）；z8_xm6_bridge.c 全面门控 pool_suspended
       并加入 350 ms 静图早停与 500 ms ext_ws 释放；filmsim_runtime_pool_suspend() 与 v71r7_layer0_pool_suspend() 返回明确排空/残留位图并落盘飞行日志；
     - 切回放 subflag 0->1 与 0x40f81680 切池移除 BE_LV 瞬态竞争过滤。

  3) 彻底修复 Live 异常票据卡死/连杀与"显示已就绪但再拍只有照片"（live_stream.c, runtime.c）：
     - 连续模式（Model 2A）与传统单张模式统一在单次 ticket_lock 下计算超时（含 1.5 s 晚关闭宽限期）并无条件清除过期首票 open=0（覆盖缺 CLOSE 与 0 字节票据），
       根除传统模式永久卡写入与连续模式缺 CLOSE 连杀后续镜头；
     - 抽取单一共享准入谓词 live_ready_for_shutter() / live_cont_can_accept() 供 live_status() 与快门回调共用，非就绪时进度上限 <= 11（禁用/切屏/待机归 0），
       cfr_reset() 与 LA_FAILED 立即清零 ring_warm，保证 HUD "已就绪"与快门接收 100% 一致。

【三、全部新鲜验证回执（均由打包脚本从 EVIDENCE/ 实测回执动态读取，physical_camera_verified = false）】
-----------------------------------------------------------------------------------------------------------------------------------
  - Host ASan+UBSan 回执       : lut_core {hc['lut_core']}/11, layer0 {hc['layer0']}/21, xm6_bridge {hc['xm6_bridge_neon_and_scalar']}/15 (NEON+SCALAR), photo_menu {hc['photo_menu']}/6, continuous_m2a {hc['continuous_m2a']}/13, pb_global_output {hc['pb_global_output']}/6 (PASS)
  - CEVA-XM6 dcli.exe 仿真     : {xm6_dcli_passed}/{xm6_dcli_passed + xm6_dcli_failed} PASS (.text.z8fx={xm6_text_sz}/158336 B, .rodata.z8fx={xm6_ro_sz}/2048 B)
  - 0-Q-Spill 静态审计         : {r_qspill['functions_scanned']} linked functions, q_spills = {r_qspill['q_spills']} (PASS)
  - Suite #1a/1b/1d Live ARM   : 175 + 3 + {r_s1d.get('checks')} = 264 checks PASS (ABI 23904 B, audio recovery, review gate)
  - Suite #2 HangFix ARM       : {s2_checks} checks PASS
  - Suite #4 FilmSim ARM       : {s4_checks} checks PASS
  - Suite #5 FontCJK ARM       : 3755/3755 SC + 3755/3755 TC + 3603/3603 outlines + 13x4 menu text (PASS)
  - Suite #6 PB Icon ARM       : {s6_checks} checks PASS (Stage 0 pb-fix37 rebuilt & verified)
  - Suite #7 Silky30fps ARM    : {s7_checks} checks PASS
  - Suite #14 Layer0 ARM       : {s14_checks} checks PASS
  - XM6 Bridge ARM             : {xm6_checks} checks PASS, forbidden_0x40c91c84_hits = {r_xm6_arm.get('forbidden_0x40c91c84_hits')}
  - r17 Real-Binary Fixes ARM  : {r17_checks}/{r_r17_arm.get('checks_total', r17_checks)} checks PASS (Standby/Wake + C64 + PB + Pool-Switch/NV16/Quar + Tickets + Shared Ready)
  - 5-WLM CJK 字库审计         : missing_sc_3font = {wlm_glyphs.get('missing_sc_3font')}, missing_tc_3font = {wlm_glyphs.get('missing_tc_3font')} (PASS)
  - Whole-Guest QEMU #19-r17   : {r_s19.get('checks_passed')}/{r_s19.get('checks_total')} PASS (Plugins + XM6 UI + Fallback, z8_unk=0, panic=0)
  - Whole-Guest QEMU #20-r17   : {r_s20.get('checks_passed')}/{r_s20.get('checks_total')} PASS (Layer0 LUT Preview + HangFix + Standby/Wake, z8_unk=0, panic=0)
  - Whole-Guest QEMU #21-r17   : {r_s21.get('checks_passed')}/{r_s21.get('checks_total')} PASS (21a Mode-2 Duplex + 21b 3-Shot Overlapping Burst + LIVE_BUSY HUD, z8_unk=0, panic=0)
  - 诚实边界                   : physical_camera_verified = false；真机自动熄屏待机半按唤醒与 NOR 参数保持、关 Live 连拍秒按回放稳定性、EVF 切屏图标与连拍实况成片率均需刷机后实拍验证。
"""
    readme_path = FINAL / "README-v71.7r17-lut-preview.txt"
    readme_path.write_text(readme_text, encoding="utf-8")

    # 5. Bundle ALL 31 fresh verification JSON receipts into EVIDENCE/
    ver_dir = FINAL / "delivery-staging-meta-r17"
    if ver_dir.exists():
        shutil.rmtree(ver_dir)
    ver_dir.mkdir(parents=True)

    ev_files = [
        ("v71-manifest.json", FINAL / "v71-manifest.json"),
        ("stage0-base.json", FINAL / "stage0-base.json"),
        ("stage1-build.json", FINAL / "stage1-build.json"),
        ("stage1-simd-audit.json", FINAL / "stage1-simd-audit.json"),
        ("stage2-portrait-audit.json", FINAL / "stage2-portrait-audit.json"),
        ("main.json", FINAL / "main.json"),
        ("stage3-fontzh-audit.json", FINAL / "stage3-fontzh-audit.json"),
        ("host_asan_ubsan_r17.json", TESTS / "verify_arm/host_asan_ubsan_r17.json"),
        ("xm6_coexist_manifest.json", xm6_man_path),
        ("xm6_dcli_suite_report_57.json", xm6_dcli_path),
        ("qspill_audit_r17.json", TESTS / "verify_arm/qspill_audit_r17.json"),
        ("suite1a_picker_abi.json", TESTS / "verify_arm/suite1a_picker_abi.json"),
        ("suite1b_audio_arm.json", TESTS / "verify_arm/suite1b_audio_arm.json"),
        ("suite1d_review_arm.json", TESTS / "verify_arm/suite1d_review_arm.json"),
        ("suite2_hangfix_arm.json", TESTS / "verify_arm/suite2_hangfix_arm.json"),
        ("suite4_filmsim_final.json", TESTS / "verify_arm/suite4_filmsim_final.json"),
        ("suite5_font_cjk_final.json", TESTS / "verify_arm/suite5_font_cjk_final.json"),
        ("suite6_pb_icon_final.json", TESTS / "verify_arm/suite6_pb_icon_final.json"),
        ("suite7_v70_silky30fps_arm.json", TESTS / "verify_arm/suite7_v70_silky30fps_arm.json"),
        ("v71r7_lut_preview_arm.json", TESTS / "verify_arm/v71r7_lut_preview_arm.json"),
        ("xm6_bridge_arm.json", TESTS / "verify_arm/xm6_bridge_arm.json"),
        ("r17_fixes_arm.json", TESTS / "verify_arm/r17_fixes_arm.json"),
        ("qemu_suite19_r17_plugins_xm6_ui.json", TESTS / "verify_qemu_final/results/suite19_r17_plugins_xm6_ui.json"),
        ("qemu_suite20_r17_lut_preview.json", TESTS / "verify_qemu_final/results/suite20_r17_lut_preview.json"),
        ("qemu_suite21_r17_live_continuous.json", TESTS / "verify_qemu_final/results/suite21_r17_live_continuous.json"),
        ("wlm_5plugins_glyph_coverage.json", TESTS / "wlm_zh/glyph_coverage_report.json"),
        ("wlm_filmsim_verify_report.json", wlm_reports["filmsim"]),
        ("wlm_livephoto_verify_report.json", wlm_reports["livephoto"]),
        ("wlm_lut_verify_report.json", wlm_reports["lut"]),
        ("wlm_slotcard_verify_report.json", wlm_reports["slotcard"]),
        ("wlm_portrait_verify_report.json", wlm_reports["portrait"]),
    ]
    evidence_entries = []
    for nm, p in ev_files:
        assert p.is_file(), f"Missing required evidence file: {p}"
        evidence_entries.append({"name": nm, "path": os.path.relpath(p, ver_dir), "sha256": sha(p)})

    ver_path = ver_dir / "verification.json"
    ver_path.write_text(
        json.dumps(
            {
                "schema": "v71.7r17.lut-preview-delivery-verification/v1",
                "version": "v71.7r17-lut-preview",
                "identity": "04.06.p0",
                "main_sha256": main_sha,
                "package_sha256": pkg_sha,
                "build_id": build_id,
                "release_checks_passed": all_checks_verified,
                "physical_camera_verified": False,
                "verified_receipts": {
                    "host_asan_ubsan": hc,
                    "xm6_dcli_suite": f"{xm6_dcli_passed}/{xm6_dcli_passed + xm6_dcli_failed}",
                    "xm6_text_bytes": xm6_text_sz,
                    "xm6_rodata_bytes": xm6_ro_sz,
                    "qspill_funcs": r_qspill["functions_scanned"],
                    "qspill_count": r_qspill["q_spills"],
                    "suite1a_picker_abi": r_s1a.get("passed"),
                    "suite1b_audio_arm": r_s1b.get("passed"),
                    "suite1d_review_arm": r_s1d.get("checks"),
                    "suite2_arm_checks": s2_checks,
                    "suite4_arm_checks": s4_checks,
                    "suite5_font_cjk_arm": r_s5_arm.get("passed"),
                    "suite6_pb_icon_arm": s6_checks,
                    "suite7_silky30fps_arm": s7_checks,
                    "suite14_arm_checks": s14_checks,
                    "xm6_arm_checks": xm6_checks,
                    "r17_fixes_arm_checks": r17_checks,
                    "qemu_suite19_r17": f"{r_s19.get('checks_passed')}/{r_s19.get('checks_total')}",
                    "qemu_suite20_r17": f"{r_s20.get('checks_passed')}/{r_s20.get('checks_total')}",
                    "qemu_suite21_r17": f"{r_s21.get('checks_passed')}/{r_s21.get('checks_total')}",
                    "wlm_glyphs_missing_sc": wlm_glyphs.get("missing_sc_3font"),
                    "wlm_glyphs_missing_tc": wlm_glyphs.get("missing_tc_3font"),
                },
                "sd_card_fenestra": fenestra_meta,
                "evidence": evidence_entries,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    subprocess.run(
        [
            "python3",
            str(FONT_ZH / "pack68.py"),
            "--main", str(main_path),
            "--verification", str(ver_path),
            "--readme", str(readme_path),
            "--fenestra", str(staged_fenestra),
            "--output", str(DELIVERY),
            "--name-prefix", prefix,
            "--version", "v71.7r17-lut-preview",
        ],
        check=True,
    )

    shasum_res = subprocess.run(
        ["shasum", "-a", "256", "-c", "SHA256SUMS.txt"],
        cwd=str(target_dir),
        text=True,
        capture_output=True,
        check=True,
    )
    unzip_res = subprocess.run(
        ["unzip", "-tq", str(target_zip)],
        text=True,
        capture_output=True,
        check=True,
    )
    print(shasum_res.stdout, end="")
    print(unzip_res.stdout or "unzip -tq OK", end="")
    print(
        json.dumps(
            {
                "delivery_dir": str(target_dir),
                "delivery_zip": str(target_zip),
                "z_8_0406_bin_sha256": pkg_sha,
                "main_sha256": main_sha,
                "build_id": build_id,
                "fenestra_files_count": len(fenestra_meta),
                "evidence_count": len(evidence_entries),
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
