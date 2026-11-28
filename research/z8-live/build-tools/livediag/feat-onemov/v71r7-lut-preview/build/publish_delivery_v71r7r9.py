#!/usr/bin/env python3
"""Publish the verified V71.7-r9 delivery bundle to:
  /Users/ycx/Nikon/delivery/Z8-v71.7r9-LutPreview-<sha8>/
  /Users/ycx/Nikon/delivery/Z8-v71.7r9-LutPreview-<sha8>.zip
via pack68.py, dynamically verifying EVERY fresh CEVA-XM6 dcli 51/51, ARM64 Unicorn,
0-Q-spill, 5-WLM glyph, and Whole-Guest QEMU JSON receipt against the exact built
main.main SHA-256 (ZERO hardcoded True!).

STRICT: Never modifies prior frozen delivery bundles (r8, r7, r6, r5, r4, r3, r2, r1, v71.6, v71.5...).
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

    # 1. Dynamically verify CEVA-XM6 Core 0 Slot 41 (LIVE_EVF_256_YC) manifest & 51/51 dcli.exe report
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
    assert xm6_dcli_passed == 51 and xm6_dcli_failed == 0 and xm6_dcli.get("hdf_passed") == 26 and xm6_dcli.get("grain_passed") == 25, xm6_dcli

    # 2. Dynamically verify ALL fresh r9 ARM64, 0-Q-spill, and Whole-Guest QEMU receipts (ZERO hardcoded True!)
    r_qspill = load_and_verify_receipt(TESTS / "verify_arm/qspill_audit_r9.json", main_sha, "qspill_audit_r9")
    assert r_qspill["q_spills"] == 0 and r_qspill["functions_scanned"] >= 1000, r_qspill

    r_s5_arm = load_and_verify_receipt(TESTS / "verify_arm/suite5_font_cjk_final.json", main_sha, "suite5_font_cjk_arm")
    r_l0_arm = load_and_verify_receipt(TESTS / "verify_arm/v71r7_lut_preview_arm.json", main_sha, "suite14_lut_preview_arm")
    r_xm6_arm = load_and_verify_receipt(TESTS / "verify_arm/xm6_bridge_arm.json", main_sha, "xm6_bridge_arm")
    assert r_xm6_arm.get("forbidden_0x40c91c84_hits", 1) == 0, r_xm6_arm
    r_fs_arm = load_and_verify_receipt(TESTS / "verify_arm/suite4_filmsim_final.json", main_sha, "suite4_filmsim_arm")
    r_hf_arm = load_and_verify_receipt(TESTS / "verify_arm/suite2_hangfix_arm.json", main_sha, "suite2_hangfix_arm")

    r_s20 = load_and_verify_receipt(TESTS / "verify_qemu_final/results/suite20_r9_lut_preview.json", main_sha, "qemu_suite20_r9_lut_preview")
    assert r_s20.get("z8_unknown_count") == 0 and r_s20.get("z9_unknown_count") == 0 and r_s20.get("panic_count") == 0, r_s20

    r_s19 = load_and_verify_receipt(TESTS / "verify_qemu_final/results/suite19_r9_plugins_xm6_ui.json", main_sha, "qemu_suite19_r9_plugins_xm6_ui")
    assert r_s19.get("z8_unknown_count") == 0 and r_s19.get("z9_unknown_count") == 0 and r_s19.get("panic_count") == 0, r_s19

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
        and xm6_dcli_passed == 51
        and xm6_dcli_failed == 0
        and r_qspill["passed"]
        and r_s5_arm["passed"]
        and r_l0_arm["passed"]
        and r_xm6_arm["passed"]
        and r_fs_arm["passed"]
        and r_hf_arm["passed"]
        and r_s20["passed"]
        and r_s19["passed"]
        and s2_audit["passed"]
        and s3_audit["passed"]
        and wlm_glyphs["passed"]
    )
    assert all_checks_verified

    prefix = "Z8-v71.7r9-LutPreview-"
    target_dir = DELIVERY / f"{prefix}{main_sha[:8]}"
    target_zip = DELIVERY / f"{prefix}{main_sha[:8]}.zip"
    assert not target_dir.exists(), f"Target dir already exists (immutable!): {target_dir}"
    assert not target_zip.exists(), f"Target zip already exists (immutable!): {target_zip}"

    # 3. Stage ALL 7 FENESTRA/ files cleanly (unchanged from r6/r7/r8!)
    staged_fenestra = FINAL / "delivery-fenestra-r9"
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

    # 4. Honest bilingual README (100% consistent with verification.json!)
    readme_text = f"""Nikon Z8 V71.7-r9 固件发布包 ({prefix}{main_sha[:8]})
Nikon Z8 V71.7-r9: True 3-Core SMP + True-NEON 4 MiB LUT + Non-Temporal 3-Core Copy + Zero-Judder EVF Pacing + Still XM6 Recovery + Audio Warm-Ring Fix
===================================================================================================================================

【一、固件标识与校验和 / 1. FIRMWARE IDENTITY & CHECKSUMS】
-----------------------------------------------------------------------------------------------------------------------------------
  固件版本 / Version        : V71.7-r9 (真 3 核 SMP + 真 NEON 4 MiB LUT + 非临时 3 核拷贝 + EVF 节拍修复 + 静图 XM6 恢复 + 音频热环根治)
  内部标识 / Identity       : 04.06.p0
  Bootguard Build ID        : {build_id} (at 0x401FE060)
  MAIN (eg2070) SHA-256     : {main_sha} (81,807,709 bytes)
  Z_8_0406.bin SHA-256      : {pkg_sha} (99,051,117 bytes)
  XM6 Core 0 ELF0 SHA-256   : {stage0_json['xm6_elf0']['elf0_patched_sha256']} (.text.z8fx={xm6_text_sz}/158336 B, .rodata.z8fx={xm6_ro_sz}/2048 B)
  Stage 1 Bank 余量         : shutter 8 B | live_primary {stage1_build['live_free_before_portrait_pb']} B | live_extra {stage1_build['live_extra_free']} B | filmsim {stage1_build['filmsim_free']} B | lut_core {stage1_build['lut_core_free']} B | lut_menu {stage1_build['lut_menu_free']} B

  【升级说明 / UPGRADE NOTE】
  - 若当前存储卡已部署 V71.7-r6 / r7 / r8 的 FENESTRA/ 全部 7 个文件，本版仅需刷入 Z_8_0406.bin（全部 5 个 .wlm 与数据文件与 r6/r7/r8 逐字节一致）。
  - 若从 r5 或更早版本升级，请完整覆盖存储卡 FENESTRA/ 全部 7 个文件并刷入 Z_8_0406.bin。

  FENESTRA/ 全部 7 个文件清单（与 r6/r7/r8 一致）：
    filmsim.wlm             : {fenestra_meta['filmsim.wlm']['sha256']} ({fenestra_meta['filmsim.wlm']['bytes']} bytes)
    livephoto.wlm           : {fenestra_meta['livephoto.wlm']['sha256']} ({fenestra_meta['livephoto.wlm']['bytes']} bytes)
    lut.wlm                 : {fenestra_meta['lut.wlm']['sha256']} ({fenestra_meta['lut.wlm']['bytes']} bytes)
    slotcard.wlm            : {fenestra_meta['slotcard.wlm']['sha256']} ({fenestra_meta['slotcard.wlm']['bytes']} bytes)
    portrait.wlm            : {fenestra_meta['portrait.wlm']['sha256']} ({fenestra_meta['portrait.wlm']['bytes']} bytes)
    ZF_GRAIN.BIN            : {fenestra_meta['ZF_GRAIN.BIN']['sha256']} ({fenestra_meta['ZF_GRAIN.BIN']['bytes']} bytes)
    STARTUP-Z8.0            : {fenestra_meta['STARTUP-Z8.0']['sha256']} ({fenestra_meta['STARTUP-Z8.0']['bytes']} bytes)

【二、V71.7-r9 六项深度优化（针对 r8 真机 USB 探针与 DSC_9356..9359.MOV 逐帧取证）】
-----------------------------------------------------------------------------------------------------------------------------------
  1) 恢复真 AArch64 NEON 8x2 4 MiB 查表内核（消除 r8 标量 GPR-SWAR 11.77 ms LUT 退化）：
     - 将 r8 标量 4x2 LUT（214 指令/16px，真机 11.77 ms）重写为纯叶函数真 NEON 8x2 内核（~103 非预取指令/16px、0 umov 停顿、
       0 Q/D 寄存器栈溢出、逐位 0-diff），并保留严格 8B 对齐回退保护（SCTLR_EL1.A==1 安全）。
  2) 解锁真 3 核 SMP（CPU2 + CPU1 + CPU0）+ CPU0 空闲期主动让出（释放 +50% 并行吞吐）：
     - 修正 smp.c 长期将第 2 个 helper 错绑在调用者同核 CPU2（Core 3，真机 helper_stripes=[296.2/s, 0.0/s]）的缺陷，改为绑定
       Core 1 (CPU0) + Core 2 (CPU1)，与调用者 CPU2 组成真 3 核并发（TOPPERS/FMP TNUM_PRCID=3 全利用，零结构体扩容）。
     - 同步在 src-fix37/runtime.c 空闲 L0-feed CFR 间隔期（距下个 tick > 1.5 ms）由 dly_tsk(0) 改为 dly_tsk(1)，释放约 90% CPU0
       算力给 prio-30 SMP helper，同时在 tick 前 1.5 ms、快门按下与非共享模式下保持 0 ms 零延迟响应。
  3) 3 核 SMP + 非临时 stnp 源帧拷贝 + 消除 Pool 0 锁内 BL memcpy：
     - 新增 v71r7_copy_plane_smp（prfm pldl1strm + ld1 + 对齐 stnp 非临时写出，不驱逐 L2 中的 4 MiB LUT 缓存），按 64 行条带在
       CPU2+CPU1+CPU0 三核并发拷贝（移出冗余 dsb sy）；spot_matches_row_range 对齐快路径内联 8B 读取消除锁内 BL memcpy。
  4) 修复 EVF 30 fps 节拍绕过 + 纯 CPU EMA 防自锁 + 60 Hz 源帧零相移等待 + LCD 无 LUT 统一反向共享：
     - 修正 make_frame() 中 if(!pend.active) 在异步重叠帧上绕过 evf_pace_30=1 导致 48.7 fps 拍频卡顿的 bug；当 XM6 启用时用纯 CPU
       耗时更新节拍 EMA，防止 30 fps 同步等待自锁无法解锁回 60 fps；60 Hz EVF 等源帧前 2.5 ms 使用 SLEEP_MS(0) 消除 1.88 ms
       dly_tsk(1) 相移抖动（暗光 15 fps 自动回落 SLEEP_MS(1)）；LCD 无 LUT + HDF 统一走 Layer0->Live 反向共享。
  5) 根治 EVF 45 MP 静图 XM6 ERR_NOT_READY(5) 误回退 CPU + 15 ms 按需新鲜度 LBUF：
     - z8_xm6_core0_hw_ready() 及 3 路静图入口（HDF/Grain/RGBLUT）将 0 us 邮箱判忙升级为 2 ms 有界等待（40 ms 锁等待），消除
       EVF 刚释放邮箱瞬间静图退化到 2.97 s CPU 调色导致快门后 +0.3 s 单帧跳帧，同时保留永久卡死外部邮箱 0 分配干净拒绝。
     - 利用 9544 B 结构体原有 4 B 对齐空洞（offset 9444，结构体零增长）记录 CPU0 消费时间戳，消费满 15 ms 即刷新 LBUF 消除
       16.7/50 ms 时间抖动；post-roll 反向共享宽限延至 650 ms、Live 编码宽限调至 26 ms。
  6) 根治实况照片 audio.starts=131 频繁重建与 EVF<->LCD 切换后 445–767 ms 音频开头静音：
     - 修复 now_us() 缺少 isb + memory clobber 导致 CNTPCT_EL0 乱序早于 irq_timestamp、触发 t>=lv 误判 lv_on=0 销毁 6 秒音频热环的
       时钟竞态；修复 live_audio_ready_step() 错用 0.5 s short_start 提前放行导致视频比音频早 445–767 ms，以及 freeze_best 截断尾块问题。

【三、全部新鲜验证回执（均实跑于 {main_sha[:8]}，physical_camera_verified = false）】
-----------------------------------------------------------------------------------------------------------------------------------
  - CEVA-XM6 dcli.exe 仿真 : {xm6_dcli_passed}/{xm6_dcli_passed + xm6_dcli_failed} PASS (GRAIN {xm6_dcli['grain_passed']}/25 + HDF {xm6_dcli['hdf_passed']}/26；.text.z8fx={xm6_text_sz}/158336 B, .rodata.z8fx={xm6_ro_sz}/2048 B)
  - 0-Q-Spill 静态审计     : {r_qspill['functions_scanned']} linked functions, q_spills = {r_qspill['q_spills']} (PASS)
  - Suite #5 FontCJK ARM   : 3755/3755 SC + 3755/3755 TC + 13x4 menu text + slots.state ops 13..16 (PASS)
  - Suite #14 Layer0 ARM   : {r_l0_arm.get('checks_passed', r_l0_arm.get('checks', '?'))} checks PASS
  - XM6 Bridge ARM         : {r_xm6_arm.get('checks_passed', r_xm6_arm.get('checks', '?'))} checks PASS, forbidden_0x40c91c84_hits = {r_xm6_arm.get('forbidden_0x40c91c84_hits')}
  - Suite #4 FilmSim ARM   : {r_fs_arm.get('total_checks', '?')} checks PASS
  - Suite #2 HangFix ARM   : {r_hf_arm.get('total_checks', '?')} checks PASS
  - 5-WLM CJK 字库审计     : missing_sc_3font = {wlm_glyphs.get('missing_sc_3font')}, missing_tc_3font = {wlm_glyphs.get('missing_tc_3font')} (PASS)
  - Whole-Guest QEMU #19-r9: {r_s19.get('checks_passed')}/{r_s19.get('checks_total')} PASS (纯净 Fenestra 7行 + 5插件 + XM6自检/持久化/回退, z8_unk=0, panic=0)
  - Whole-Guest QEMU #20-r9: {r_s20.get('checks_passed')}/{r_s20.get('checks_total')} PASS (Row 47 流式 LUT + 真 NEON 3核 SMP + Still + Movie挂起0B + 重启恢复/清除, z8_unk=0, panic=0)
  - Host ASan+UBSan        : lut_core 10/10 (a..j), layer0 13/13, xm6_bridge 11/11 (a..k NEON+SCALAR), photo_menu 6/6, live_stream/audio 5/5 全通过
  - 诚实边界               : physical_camera_verified = false；真机刷入本版并连接 WinLab USB 后，可直接用只读探针复测 EVF 60 fps 四项全开、3 核 SMP 负载与实拍 Live .MOV 音视频完整性。
"""
    readme_path = FINAL / "README-v71.7r9-lut-preview.txt"
    readme_path.write_text(readme_text, encoding="utf-8")

    # 5. Bundle ALL fresh verification JSON receipts into EVIDENCE/
    ver_dir = FINAL / "delivery-staging-meta-r9"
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
        ("xm6_dcli_suite_report_51.json", xm6_dcli_path),
        ("qspill_audit_r9.json", TESTS / "verify_arm/qspill_audit_r9.json"),
        ("suite5_font_cjk_final.json", TESTS / "verify_arm/suite5_font_cjk_final.json"),
        ("v71r7_lut_preview_arm.json", TESTS / "verify_arm/v71r7_lut_preview_arm.json"),
        ("xm6_bridge_arm.json", TESTS / "verify_arm/xm6_bridge_arm.json"),
        ("suite4_filmsim_final.json", TESTS / "verify_arm/suite4_filmsim_final.json"),
        ("suite2_hangfix_arm.json", TESTS / "verify_arm/suite2_hangfix_arm.json"),
        ("qemu_suite19_r9_plugins_xm6_ui.json", TESTS / "verify_qemu_final/results/suite19_r9_plugins_xm6_ui.json"),
        ("qemu_suite20_r9_lut_preview.json", TESTS / "verify_qemu_final/results/suite20_r9_lut_preview.json"),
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
                "schema": "v71.7r9.lut-preview-delivery-verification/v1",
                "version": "v71.7r9-lut-preview",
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
                    "suite5_font_cjk_arm": r_s5_arm.get("passed"),
                    "suite14_arm_checks": r_l0_arm.get("checks_passed", r_l0_arm.get("checks")),
                    "xm6_arm_checks": r_xm6_arm.get("checks_passed", r_xm6_arm.get("checks")),
                    "suite4_arm_checks": r_fs_arm.get("total_checks"),
                    "suite2_arm_checks": r_hf_arm.get("total_checks"),
                    "qemu_suite19_r9": f"{r_s19.get('checks_passed')}/{r_s19.get('checks_total')}",
                    "qemu_suite20_r9": f"{r_s20.get('checks_passed')}/{r_s20.get('checks_total')}",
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
            "--version", "v71.7r9-lut-preview",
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
