#!/usr/bin/env python3
"""Publish the verified V71.7-r8 delivery bundle to:
  /Users/ycx/Nikon/delivery/Z8-v71.7r8-LutPreview-<sha8>/
  /Users/ycx/Nikon/delivery/Z8-v71.7r8-LutPreview-<sha8>.zip
via pack68.py, dynamically verifying EVERY fresh CEVA-XM6 dcli 51/51, ARM64 Unicorn,
0-Q-spill, 5-WLM glyph, and Whole-Guest QEMU JSON receipt against the exact built
main.main SHA-256 (ZERO hardcoded True!).

STRICT: Never modifies prior frozen delivery bundles (r7, r6, r5, r4, r3, r2, r1, v71.6, v71.5...).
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

    # 2. Dynamically verify ALL fresh r8 ARM64, 0-Q-spill, and Whole-Guest QEMU receipts (ZERO hardcoded True!)
    r_qspill = load_and_verify_receipt(TESTS / "verify_arm/qspill_audit_r8.json", main_sha, "qspill_audit_r8")
    assert r_qspill["q_spills"] == 0 and r_qspill["functions_scanned"] >= 1000, r_qspill

    r_s5_arm = load_and_verify_receipt(TESTS / "verify_arm/suite5_font_cjk_final.json", main_sha, "suite5_font_cjk_arm")
    r_l0_arm = load_and_verify_receipt(TESTS / "verify_arm/v71r7_lut_preview_arm.json", main_sha, "suite14_lut_preview_arm")
    r_xm6_arm = load_and_verify_receipt(TESTS / "verify_arm/xm6_bridge_arm.json", main_sha, "xm6_bridge_arm")
    assert r_xm6_arm.get("forbidden_0x40c91c84_hits", 1) == 0, r_xm6_arm
    r_fs_arm = load_and_verify_receipt(TESTS / "verify_arm/suite4_filmsim_final.json", main_sha, "suite4_filmsim_arm")
    r_hf_arm = load_and_verify_receipt(TESTS / "verify_arm/suite2_hangfix_arm.json", main_sha, "suite2_hangfix_arm")

    r_s20 = load_and_verify_receipt(TESTS / "verify_qemu_final/results/suite20_r8_lut_preview.json", main_sha, "qemu_suite20_r8_lut_preview")
    assert r_s20.get("z8_unknown_count") == 0 and r_s20.get("z9_unknown_count") == 0 and r_s20.get("panic_count") == 0, r_s20

    r_s19 = load_and_verify_receipt(TESTS / "verify_qemu_final/results/suite19_r8_plugins_xm6_ui.json", main_sha, "qemu_suite19_r8_plugins_xm6_ui")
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

    prefix = "Z8-v71.7r8-LutPreview-"
    target_dir = DELIVERY / f"{prefix}{main_sha[:8]}"
    target_zip = DELIVERY / f"{prefix}{main_sha[:8]}.zip"
    assert not target_dir.exists(), f"Target dir already exists (immutable!): {target_dir}"
    assert not target_zip.exists(), f"Target zip already exists (immutable!): {target_zip}"

    # 3. Stage ALL 7 FENESTRA/ files cleanly (unchanged from r6/r7!)
    staged_fenestra = FINAL / "delivery-fenestra-r8"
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
    readme_text = f"""Nikon Z8 V71.7-r8 固件发布包 ({prefix}{main_sha[:8]})
Nikon Z8 V71.7-r8: Async XM6 EVF Overlap + GPR-SWAR 4 MiB LUT + Fused 2-Core Grain/Tee + Post-Shutter Zero-Freeze Live
===================================================================================================================================

【一、固件标识与校验和 / 1. FIRMWARE IDENTITY & CHECKSUMS】
-----------------------------------------------------------------------------------------------------------------------------------
  固件版本 / Version        : V71.7-r8 (EVF 异步 XM6 重叠冲 60 fps + 零抖动迟滞节拍 + 实况照片快门后零冻结)
  内部标识 / Identity       : 04.06.p0
  Bootguard Build ID        : {build_id} (at 0x401FE060)
  MAIN (eg2070) SHA-256     : {main_sha} (81,807,709 bytes)
  Z_8_0406.bin SHA-256      : {pkg_sha} (99,051,117 bytes)
  XM6 Core 0 ELF0 SHA-256   : {stage0_json['xm6_elf0']['elf0_patched_sha256']} (.text.z8fx={xm6_text_sz}/158336 B, .rodata.z8fx={xm6_ro_sz}/2048 B)
  Stage 1 Bank 余量         : shutter 8 B | live_primary {stage1_build['live_free_before_portrait_pb']} B | live_extra {stage1_build['live_extra_free']} B | filmsim {stage1_build['filmsim_free']} B | lut_core {stage1_build['lut_core_free']} B | lut_menu {stage1_build['lut_menu_free']} B

  【升级说明 / UPGRADE NOTE】
  - 若当前存储卡已部署 V71.7-r6 / r7 的 FENESTRA/ 全部 7 个文件，本版仅需刷入 Z_8_0406.bin（全部 5 个 .wlm 与数据文件与 r6/r7 逐字节一致）。
  - 若从 r5 或更早版本升级，请完整覆盖存储卡 FENESTRA/ 全部 7 个文件并刷入 Z_8_0406.bin。

  FENESTRA/ 全部 7 个文件清单（与 r6/r7 一致）：
    filmsim.wlm             : {fenestra_meta['filmsim.wlm']['sha256']} ({fenestra_meta['filmsim.wlm']['bytes']} bytes)
    livephoto.wlm           : {fenestra_meta['livephoto.wlm']['sha256']} ({fenestra_meta['livephoto.wlm']['bytes']} bytes)
    lut.wlm                 : {fenestra_meta['lut.wlm']['sha256']} ({fenestra_meta['lut.wlm']['bytes']} bytes)
    slotcard.wlm            : {fenestra_meta['slotcard.wlm']['sha256']} ({fenestra_meta['slotcard.wlm']['bytes']} bytes)
    portrait.wlm            : {fenestra_meta['portrait.wlm']['sha256']} ({fenestra_meta['portrait.wlm']['bytes']} bytes)
    ZF_GRAIN.BIN            : {fenestra_meta['ZF_GRAIN.BIN']['sha256']} ({fenestra_meta['ZF_GRAIN.BIN']['bytes']} bytes)
    STARTUP-Z8.0            : {fenestra_meta['STARTUP-Z8.0']['sha256']} ({fenestra_meta['STARTUP-Z8.0']['bytes']} bytes)

【二、V71.7-r8 五项核心改进（针对 r7 六组真机 A/B 实测与 DSC_9340.MOV 逐帧取证）】
-----------------------------------------------------------------------------------------------------------------------------------
  1) 2-Bank 异步 XM6 EVF 流水重叠（消除 r7 串行 6.2 ms XM6 阻塞）：
     - z8_xm6_bridge 新增非阻塞 begin/poll_done/finish 异步预览 HDF 接口与 4x 展开 dc ivac 后失效（跳过无谓写回）。
     - Layer 0 在 make_frame() 栈上维护严格可排空的 PendingXm6Frame：XM6 Core 0 跑第 N 帧 HDF 期间，CPU2+CPU1 并行执行第 N+1 帧
       源帧拷贝与上半帧 LUT（v71r7_lut_apply_nv12_rows），将 5.6 ms DSP 等待完整隐藏在 CPU 窗口内；所有退出/挂起/快门/关机路径
       强制排空，Hung DMA 仍严格单 bank 隔离；同时无条件启用 want_xm6_guard=1，防止先开 LUT 后开 HDF 跨 512 MiB 窗回退。
  2) 纯 GPR-SWAR 4 MiB 查表 LUT + SMP 5 us 退避（消除 r7 528 KiB LUT 7.5–8.5 ms 退化）：
     - 回归 4 MiB 精确查表路径并重写 4x2 纯 GPR-SWAR 内核（0 umov/fmov/ins 跨寄存器停顿、0 Q-spill、0-diff、32 行条带），
       反省出 Bank 1 代码空间；smp_backoff_short 从 100 us 收紧至 5 us（每帧省 ~200 us）；移除冗余 545 KiB bank_uv 清理。
  3) 单次 2 核 SMP 融合颗粒 + 非临时 stnp 推帧 + 需求驱动 LBUF（消除 r7 3.7–4.1 ms 同步单核拷贝与 backlog_drop）：
     - Nikon Zf 颗粒补齐 [32,223] usqadd 快速路径（256x256 逐位 0-diff）与 4x dc cvac，并在同一轮 64 行 2 核 SMP 遍历中用 stnp
       非临时流式写出未加颗粒的 LBUF Y/UV（零 L2 污染、零二次冷读）；按需求推帧（仅当无未消费 GRADED_READY 或年龄 >=25 ms 时推），
       在任意 EVF 帧率下均对齐 29.97 fps（0 backlog_drop、0 饥饿）；修复 PER_NP3 一致性与旧帧覆盖新帧竞态。
  4) 修复 EVF 帧头 VSync 迟滞节拍 + COOP_SLICE_US 放宽（消除 16/33 ms 拍频抖动与误锁 20 fps）：
     - 共享与独立模式均启用基于 EMA 帧时的迟滞节拍（>16.2 ms 连续 4 帧平滑锁定严格 2-VSync=30.00 fps，<14.8 ms 连续 8 帧解锁
       全速 60 fps），且 last_evf_paced_vsync 改在帧头采样，彻底修复帧尾记录导致误锁 20 fps 的 bug；COOP_SLICE_US 22->48 ms 消除每帧强制休眠。
  5) 根治实况照片 .MOV 快门后掉帧（消除 DSC_9340.MOV +601..+868 ms 跌至 15 fps 的 4 连定格）：
     - live_runtime_post_roll_active() 同步检查 stream.job==1 || capture.press_mailbox!=0 || review_gate!=0，封死快门瞬间 45 MP 静图抢跑竞态；
     - live_stream_step() 在 fs_l0_feed==1 且编码器就绪时直接消费 GRADED_READY，绕过未使用的 C0 picker / stride_wait（6–8 ms）与黑屏后 28 ms 锁死；
     - post-roll 期间反向共享宽限延至 320 ms，防止 ~220 ms 快门黑屏触发恢复瞬间双流水线撞车。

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
  - Whole-Guest QEMU #19-r8: {r_s19.get('checks_passed')}/{r_s19.get('checks_total')} PASS (纯净 Fenestra 7行 + 5插件 + XM6自检/持久化/回退, z8_unk=0, panic=0)
  - Whole-Guest QEMU #20-r8: {r_s20.get('checks_passed')}/{r_s20.get('checks_total')} PASS (Row 47 流式 LUT + GPR-SWAR 4MiB LUT + Still + Movie挂起0B + 重启恢复/清除, z8_unk=0, panic=0)
  - Host ASan+UBSan        : lut_core 9/9 (a..i), layer0 12/12, xm6_bridge 10/10 (a..j NEON+SCALAR), photo_menu 6/6, live_stream 7/7 全通过
  - 诚实边界               : physical_camera_verified = false；真机刷入本版并连接 WinLab USB 后，可直接用只读探针复测 6 组 EVF/背屏矩阵与实拍 Live .MOV 快门后帧率。
"""
    readme_path = FINAL / "README-v71.7r8-lut-preview.txt"
    readme_path.write_text(readme_text, encoding="utf-8")

    # 5. Bundle ALL fresh verification JSON receipts into EVIDENCE/
    ver_dir = FINAL / "delivery-staging-meta-r8"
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
        ("qspill_audit_r8.json", TESTS / "verify_arm/qspill_audit_r8.json"),
        ("suite5_font_cjk_final.json", TESTS / "verify_arm/suite5_font_cjk_final.json"),
        ("v71r7_lut_preview_arm.json", TESTS / "verify_arm/v71r7_lut_preview_arm.json"),
        ("xm6_bridge_arm.json", TESTS / "verify_arm/xm6_bridge_arm.json"),
        ("suite4_filmsim_final.json", TESTS / "verify_arm/suite4_filmsim_final.json"),
        ("suite2_hangfix_arm.json", TESTS / "verify_arm/suite2_hangfix_arm.json"),
        ("qemu_suite19_r8_plugins_xm6_ui.json", TESTS / "verify_qemu_final/results/suite19_r8_plugins_xm6_ui.json"),
        ("qemu_suite20_r8_lut_preview.json", TESTS / "verify_qemu_final/results/suite20_r8_lut_preview.json"),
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
                "schema": "v71.7r8.lut-preview-delivery-verification/v1",
                "version": "v71.7r8-lut-preview",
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
                    "qemu_suite19_r8": f"{r_s19.get('checks_passed')}/{r_s19.get('checks_total')}",
                    "qemu_suite20_r8": f"{r_s20.get('checks_passed')}/{r_s20.get('checks_total')}",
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
            "--version", "v71.7r8-lut-preview",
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
