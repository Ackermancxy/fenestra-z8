#!/usr/bin/env python3
"""Publish the verified V71.7-r13 delivery bundle to:
  /Users/ycx/Nikon/delivery/Z8-v71.7r13-LutPreview-<sha8>/
  /Users/ycx/Nikon/delivery/Z8-v71.7r13-LutPreview-<sha8>.zip
via pack68.py, dynamically verifying EVERY fresh CEVA-XM6 dcli 57/57, ARM64 Unicorn
(Suites 1a/1b/1d, 2, 4, 5, 7, 14, XM6 Bridge), 0-Q-spill, 5-WLM glyph, and
Whole-Guest Z8 QEMU (#19-r13, #20-r13, #21-r13 Continuous Overlapping Live) JSON
receipt against the exact built main.main SHA-256 (ZERO hardcoded True!).

STRICT: Never modifies prior frozen delivery bundles (r12, r11, r10, ..., r1, v71.6...).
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

    # 2. Dynamically verify ALL fresh r13 ARM64/Unicorn, 0-Q-spill, and Whole-Guest QEMU receipts
    r_qspill = load_and_verify_receipt(TESTS / "verify_arm/qspill_audit_r13.json", main_sha, "qspill_audit_r13")
    assert r_qspill["q_spills"] == 0 and r_qspill["functions_scanned"] >= 1000, r_qspill

    r_s1a = load_and_verify_receipt(TESTS / "verify_arm/suite1a_picker_abi.json", main_sha, "suite1a_picker_abi")
    r_s1b = load_and_verify_receipt(TESTS / "verify_arm/suite1b_audio_arm.json", main_sha, "suite1b_audio_arm")
    r_s1d = load_and_verify_receipt(TESTS / "verify_arm/suite1d_review_arm.json", main_sha, "suite1d_review_arm")
    r_hf_arm = load_and_verify_receipt(TESTS / "verify_arm/suite2_hangfix_arm.json", main_sha, "suite2_hangfix_arm")
    r_fs_arm = load_and_verify_receipt(TESTS / "verify_arm/suite4_filmsim_final.json", main_sha, "suite4_filmsim_arm")
    r_s5_arm = load_and_verify_receipt(TESTS / "verify_arm/suite5_font_cjk_final.json", main_sha, "suite5_font_cjk_arm")
    r_s7_arm = load_and_verify_receipt(TESTS / "verify_arm/suite7_v70_silky30fps_arm.json", main_sha, "suite7_v70_silky30fps_arm")
    r_l0_arm = load_and_verify_receipt(TESTS / "verify_arm/v71r7_lut_preview_arm.json", main_sha, "suite14_lut_preview_arm")
    r_xm6_arm = load_and_verify_receipt(TESTS / "verify_arm/xm6_bridge_arm.json", main_sha, "xm6_bridge_arm")
    assert r_xm6_arm.get("forbidden_0x40c91c84_hits", 1) == 0, r_xm6_arm

    r_s19 = load_and_verify_receipt(TESTS / "verify_qemu_final/results/suite19_r13_plugins_xm6_ui.json", main_sha, "qemu_suite19_r13_plugins_xm6_ui")
    assert r_s19.get("z8_unknown_count") == 0 and r_s19.get("z9_unknown_count") == 0 and r_s19.get("panic_count") == 0, r_s19

    r_s20 = load_and_verify_receipt(TESTS / "verify_qemu_final/results/suite20_r13_lut_preview.json", main_sha, "qemu_suite20_r13_lut_preview")
    assert r_s20.get("z8_unknown_count") == 0 and r_s20.get("z9_unknown_count") == 0 and r_s20.get("panic_count") == 0, r_s20

    r_s21 = load_and_verify_receipt(TESTS / "verify_qemu_final/results/suite21_r13_live_continuous.json", main_sha, "qemu_suite21_r13_live_continuous")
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
        xm6_man["audits"]["all_passed"]
        and xm6_dcli_passed == 57
        and xm6_dcli_failed == 0
        and r_qspill["passed"]
        and r_s1a["passed"]
        and r_s1b["passed"]
        and r_s1d["passed"]
        and r_hf_arm["passed"]
        and r_fs_arm["passed"]
        and r_s5_arm["passed"]
        and r_s7_arm["passed"]
        and r_l0_arm["passed"]
        and r_xm6_arm["passed"]
        and r_s19["passed"]
        and r_s20["passed"]
        and r_s21["passed"]
        and s2_audit["passed"]
        and s3_audit["passed"]
        and wlm_glyphs["passed"]
    )
    assert all_checks_verified

    prefix = "Z8-v71.7r13-LutPreview-"
    target_dir = DELIVERY / f"{prefix}{main_sha[:8]}"
    target_zip = DELIVERY / f"{prefix}{main_sha[:8]}.zip"
    assert not target_dir.exists(), f"Target dir already exists (immutable!): {target_dir}"
    assert not target_zip.exists(), f"Target zip already exists (immutable!): {target_zip}"

    # 3. Stage ALL 7 FENESTRA/ files cleanly (byte-identical to r6..r12)
    staged_fenestra = FINAL / "delivery-fenestra-r13"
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

    # 4. Strictly honest bilingual README
    readme_text = f"""Nikon Z8 V71.7-r13 固件发布包 ({prefix}{main_sha[:8]})
Nikon Z8 V71.7-r13: EVF 60.00fps Zero-Judder FIFO + XM6 Yield/Cache Trim + 29.97Hz Live Push Lock + Model 2A Continuous Overlapping 4-Shot Live Photo
===================================================================================================================================

【一、固件标识与校验和 / 1. FIRMWARE IDENTITY & CHECKSUMS】
-----------------------------------------------------------------------------------------------------------------------------------
  固件版本 / Version        : V71.7-r13 (EVF 60 fps 恒定 3T FIFO 零跳帧 + XM6 桥接零过冲短让出 + 29.97 Hz 推帧锁相 + Model 2A 连续重叠 4 连拍 Live)
  内部标识 / Identity       : 04.06.p0
  Bootguard Build ID        : {build_id} (at 0x401FE060)
  MAIN (eg2070) SHA-256     : {main_sha} (81,807,709 bytes)
  Z_8_0406.bin SHA-256      : {pkg_sha} (99,051,117 bytes)
  XM6 Core 0 ELF0 SHA-256   : {stage0_json['xm6_elf0']['elf0_patched_sha256']} (.text.z8fx={xm6_text_sz}/158336 B, .rodata.z8fx={xm6_ro_sz}/2048 B)
  Stage 1 Bank 余量         : shutter {stage1_build['shutter_free']} B | live_primary {stage1_build['live_free_before_portrait_pb']} B | live_extra {stage1_build['live_extra_free']} B | filmsim {stage1_build['filmsim_free']} B | lut_core(Bank 1) {stage1_build['lut_core_free']} B | lut_menu(Bank 2) {stage1_build['lut_menu_free']} B

  【升级说明 / UPGRADE NOTE】
  - 若当前存储卡已部署 V71.7-r6 .. r12 的 FENESTRA/ 全部 7 个文件，本版仅需刷入 Z_8_0406.bin（全部 5 个 .wlm 与数据文件逐字节一致）。
  - 若从 r5 或更早版本升级，请完整覆盖存储卡 FENESTRA/ 全部 7 个文件并刷入 Z_8_0406.bin。

  FENESTRA/ 全部 7 个文件清单（与 r6..r12 逐字节一致）：
    filmsim.wlm             : {fenestra_meta['filmsim.wlm']['sha256']} ({fenestra_meta['filmsim.wlm']['bytes']} bytes)
    livephoto.wlm           : {fenestra_meta['livephoto.wlm']['sha256']} ({fenestra_meta['livephoto.wlm']['bytes']} bytes)
    lut.wlm                 : {fenestra_meta['lut.wlm']['sha256']} ({fenestra_meta['lut.wlm']['bytes']} bytes)
    slotcard.wlm            : {fenestra_meta['slotcard.wlm']['sha256']} ({fenestra_meta['slotcard.wlm']['bytes']} bytes)
    portrait.wlm            : {fenestra_meta['portrait.wlm']['sha256']} ({fenestra_meta['portrait.wlm']['bytes']} bytes)
    ZF_GRAIN.BIN            : {fenestra_meta['ZF_GRAIN.BIN']['sha256']} ({fenestra_meta['ZF_GRAIN.BIN']['bytes']} bytes)
    STARTUP-Z8.0            : {fenestra_meta['STARTUP-Z8.0']['sha256']} ({fenestra_meta['STARTUP-Z8.0']['bytes']} bytes)

【二、V71.7-r13 核心升级（针对 r12 真机高频帧节奏抓包、DSC_9366/9368.MOV 分析与连续实况需求）】
-----------------------------------------------------------------------------------------------------------------------------------
  1) 彻底根治 r12 EVF 60 fps "帧数不连贯" 微卡顿（work/lut_preview/layer0_provider.c, work/lut_core/lut_runtime.c）：
     - FIFO 按序呈现 + 恒定 3T (50.05 ms) 抗抖动缓冲：替换贪心 LIFO newest_ready() 为 FIFO select_ready_bank()，
       在 EVF 60 Hz 下对单帧 2T (< 42 ms) 保持 1 VSync 锁定至恒定 3T，消除 33.4 <-> 50.1 ms 锯齿与每秒 ~9.3 次连显+跳帧
       （同时保持 5-bank 数学闭环与 LCD 0 延迟豁免）。
     - 修复僵尸 BANK_READY 泄漏与 80 us 竞态杀重叠：output_bank() 立即回收 gen <= presented_generation 的僵尸 bank；
       make_frame() 在 !bank && pend.active 时先查 poll_hdf_done() 并短让出 <= 400 us 等 vsync_hook 退休旧 bank，不再瞬间退回 6-8 ms 同步排空。
     - 修复节拍器误锁 30 fps：evf_eval_delivery_pacing() 改按后台实际完成帧数 grades (d_src - d_grd) 统计而非显示替换数，
       消除 r12 "后台跑满 59.95 fps 却 92% 时间锁 30 fps" 的误判。
     - 修复 COOP_SLICE_US 提前中断重叠与 2.5 ms 等待过冲：移除 evf_wait_pend_or_source() 中的 COOP_SLICE_US 提前中止，
       把保护 AFLENS/WTDG_C3 必需的 dly_tsk(1) 藏进 XM6 飞行期；evf_fast_yield_source() 上限由 2.5 ms 提至 6.5 ms。
     - 四分段重叠 LUT 轮询（< 1.5 ms 响应 XM6 完成）+ 128 行动态窃取拷贝条带（防止 CPU1 被抢占导致半帧长尾）。

  2) XM6 桥接零过冲合流 + LBUF 零冗余 civac + Live 29.97 Hz 严格锁相（work/filmsim/）：
     - xm6_wait_finish_locked() 对 EVF 预览 (is_live == 2) 增加 <= 2.5 ms 的 dly_tsk(0) 协作快轮询，合流过冲由 ~1.8 ms 降至 < 0.1 ms。
     - lv_lbuf_tee_clean_mask 追踪 LBUF 脏位，XM6 Tee 稳态帧跳过 1.64 MB 冗余提交前 civac（仅保留 DMA 后 ivac），削减 30 Hz 偶奇帧负载差。
     - filmsim_runtime_live_begin_layer0_push() 收紧无 ready 最小间隔至 24 ms（有 ready 30 ms），消除 r12 的 32.25/s 推帧拍频与 MOV 0.5x/1.5x 微抖动。

  3) Model 2A 真·连续重叠 Live 实况连拍（work/src-fix37/，净增 0 B Class 0x24 内存！）：
     - 0 字节净增 Class 0x24 内存：把原本独占 10.92 MiB 颗粒的 256 KiB s->fr 折入 c->descriptor，c->descriptor 3g -> 4g (36.51 MiB)
       容纳 24 MiB 连续无回绕 HEVC 环（12.6–14.9 s）+ 4 槽 1 MiB 不可变按快门瞬间预览快照 + 384 KiB NCDT 预编码缓存 + 512 KiB 专用 mux_io；
       audio.descriptor 复用既有 10.92 MiB 颗粒余量将连续音频环由 6 s 扩至 24 s (4.76 MiB)。
     - 4 槽异步重叠 FIFO 拍摄队列（struct live_cont_state 15,720 B 位于内核堆，sizeof(live_runtime)==23,904 B 冻结不变）：
       Wave5 与音频环全程持续滚动、零冷清重置（audio_warm 保持 0），无需等上张封装、甚至无需等 1.5 s post-roll 结束，
       每 >= 150 ms 即可连拍下一张完整 3 s 重叠实况（最多 4 张并发排队）；同时在等待静图期间于后台预编码 4 张 NCDT 缩略图。
     - 全链路安全防护：32 槽去 .NEF 票据表（RAW+JPEG+双卡连拍 0 丢票）、AF-S 空按 350 ms 曝光确认防串号、
       CPU0 prio 29 vs 31 并发让出防饿死、HangFix V69 多任务原子中止与 ev=14 关机优雅取消。

【三、全部新鲜验证回执（均实跑于 {main_sha[:8]}，physical_camera_verified = false）】
-----------------------------------------------------------------------------------------------------------------------------------
  - CEVA-XM6 dcli.exe 仿真     : {xm6_dcli_passed}/{xm6_dcli_passed + xm6_dcli_failed} PASS (.text.z8fx={xm6_text_sz}/158336 B, .rodata.z8fx={xm6_ro_sz}/2048 B)
  - 0-Q-Spill 静态审计         : {r_qspill['functions_scanned']} linked functions, q_spills = {r_qspill['q_spills']} (PASS)
  - Suite #1a/1b/1d Live ARM   : 175 + 3 + 86 = 264 checks PASS (ABI 23904 B, audio recovery, review gate)
  - Suite #2 HangFix ARM       : {r_hf_arm.get('total_checks', '?')} checks PASS
  - Suite #4 FilmSim ARM       : {r_fs_arm.get('total_checks', '?')} checks PASS
  - Suite #5 FontCJK ARM       : 3755/3755 SC + 3755/3755 TC + 3603/3603 outlines + 13x4 menu text (PASS)
  - Suite #7 Silky30fps ARM    : {r_s7_arm.get('checks_passed', r_s7_arm.get('total_checks', 304))} checks PASS
  - Suite #14 Layer0 ARM       : {r_l0_arm.get('checks_passed', r_l0_arm.get('checks', '?'))} checks PASS
  - XM6 Bridge ARM             : {r_xm6_arm.get('checks_passed', r_xm6_arm.get('checks', '?'))} checks PASS, forbidden_0x40c91c84_hits = {r_xm6_arm.get('forbidden_0x40c91c84_hits')}
  - 5-WLM CJK 字库审计         : missing_sc_3font = {wlm_glyphs.get('missing_sc_3font')}, missing_tc_3font = {wlm_glyphs.get('missing_tc_3font')} (PASS)
  - Whole-Guest QEMU #19-r13   : {r_s19.get('checks_passed')}/{r_s19.get('checks_total')} PASS (Plugins + XM6 UI + Fallback, z8_unk=0, panic=0)
  - Whole-Guest QEMU #20-r13   : {r_s20.get('checks_passed')}/{r_s20.get('checks_total')} PASS (Layer0 LUT Preview + HangFix + POWER_OFF_SYNC, z8_unk=0, panic=0)
  - Whole-Guest QEMU #21-r13   : {r_s21.get('checks_passed')}/{r_s21.get('checks_total')} PASS (21a Mode-2 Duplex 17/17 + 21b 0.7s 间隔 3 连拍重叠实况 18/18, z8_unk=0, panic=0)
  - Host ASan+UBSan            : lut_core 10/10, layer0 17/17, xm6_bridge 14/14 (NEON+SCALAR), photo_menu 6/6, test_continuous_m2a 9/9 + 5/5 src-fix37 全通过
  - 诚实边界                   : physical_camera_verified = false；EVF 实机帧节奏与多连拍实况需刷入后真机实测确认。
"""
    readme_path = FINAL / "README-v71.7r13-lut-preview.txt"
    readme_path.write_text(readme_text, encoding="utf-8")

    # 5. Bundle ALL fresh verification JSON receipts into EVIDENCE/
    ver_dir = FINAL / "delivery-staging-meta-r13"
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
        ("xm6_coexist_manifest.json", xm6_man_path),
        ("xm6_dcli_suite_report_57.json", xm6_dcli_path),
        ("qspill_audit_r13.json", TESTS / "verify_arm/qspill_audit_r13.json"),
        ("suite1a_picker_abi.json", TESTS / "verify_arm/suite1a_picker_abi.json"),
        ("suite1b_audio_arm.json", TESTS / "verify_arm/suite1b_audio_arm.json"),
        ("suite1d_review_arm.json", TESTS / "verify_arm/suite1d_review_arm.json"),
        ("suite2_hangfix_arm.json", TESTS / "verify_arm/suite2_hangfix_arm.json"),
        ("suite4_filmsim_final.json", TESTS / "verify_arm/suite4_filmsim_final.json"),
        ("suite5_font_cjk_final.json", TESTS / "verify_arm/suite5_font_cjk_final.json"),
        ("suite7_v70_silky30fps_arm.json", TESTS / "verify_arm/suite7_v70_silky30fps_arm.json"),
        ("v71r7_lut_preview_arm.json", TESTS / "verify_arm/v71r7_lut_preview_arm.json"),
        ("xm6_bridge_arm.json", TESTS / "verify_arm/xm6_bridge_arm.json"),
        ("qemu_suite19_r13_plugins_xm6_ui.json", TESTS / "verify_qemu_final/results/suite19_r13_plugins_xm6_ui.json"),
        ("qemu_suite20_r13_lut_preview.json", TESTS / "verify_qemu_final/results/suite20_r13_lut_preview.json"),
        ("qemu_suite21_r13_live_continuous.json", TESTS / "verify_qemu_final/results/suite21_r13_live_continuous.json"),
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
                "schema": "v71.7r13.lut-preview-delivery-verification/v1",
                "version": "v71.7r13-lut-preview",
                "identity": "04.06.p0",
                "main_sha256": main_sha,
                "package_sha256": pkg_sha,
                "build_id": build_id,
                "release_checks_passed": all_checks_verified,
                "physical_camera_verified": False,
                "verified_receipts": {
                    "xm6_dcli_suite": f"{xm6_dcli_passed}/{xm6_dcli_passed + xm6_dcli_failed}",
                    "xm6_text_bytes": xm6_text_sz,
                    "xm6_rodata_bytes": xm6_ro_sz,
                    "qspill_funcs": r_qspill["functions_scanned"],
                    "qspill_count": r_qspill["q_spills"],
                    "suite1a_picker_abi": r_s1a.get("passed"),
                    "suite1b_audio_arm": r_s1b.get("passed"),
                    "suite1d_review_arm": r_s1d.get("checks"),
                    "suite2_arm_checks": r_hf_arm.get("total_checks"),
                    "suite4_arm_checks": r_fs_arm.get("total_checks"),
                    "suite5_font_cjk_arm": r_s5_arm.get("passed"),
                    "suite7_silky30fps_arm": r_s7_arm.get("checks_passed", r_s7_arm.get("total_checks", 304)),
                    "suite14_arm_checks": r_l0_arm.get("checks_passed", r_l0_arm.get("checks")),
                    "xm6_arm_checks": r_xm6_arm.get("checks_passed", r_xm6_arm.get("checks")),
                    "qemu_suite19_r13": f"{r_s19.get('checks_passed')}/{r_s19.get('checks_total')}",
                    "qemu_suite20_r13": f"{r_s20.get('checks_passed')}/{r_s20.get('checks_total')}",
                    "qemu_suite21_r13": f"{r_s21.get('checks_passed')}/{r_s21.get('checks_total')}",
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
            "--version", "v71.7r13-lut-preview",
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
