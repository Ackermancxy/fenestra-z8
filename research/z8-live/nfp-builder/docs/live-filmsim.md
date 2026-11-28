# 实况照片与胶片模拟套件（V71.7-r17）/ Live Photo & FilmSim Suite (V71.7-r17)

> 本功能组基于官方 Nikon Z8 C 3.11 固件，完整包含重定位后的 NFP v0.5.1 全部四组功能，并叠加 V71.7-r17 实况照片、胶片模拟、实时 3D LUT 预览、CEVA-XM6 融合颗粒与光学柔焦（HDF）、人像调色、CJK 扩展字库、双卡槽管理及 C64 i 菜单插件体系。

## 功能概览

- **连续实况照片（Model 2A Continuous Live Photo）**：支持 4 并发重叠实况连拍（24 MiB L1 零锁环形缓冲 + 自动三级内存回退），快门后 45 MP 静图顺延并即时就绪，消除后半段帧率冻结；EVF/LCD 顶栏 `◎LIVE` 图标稳定挂载，支持保存中显示加载状态。
- **胶片模拟与 60 fps 均匀节拍实时 3D LUT 预览（FilmSim & LUT）**：采用 528 KiB L2 常驻预烘焙 64×64×33 YCbCr 3D LUT、FIFO 有序双就绪送显与防闪原厂帧自旋锁，改善 EVF 60 Hz 摇镜连贯性；拍照后台静图调色期间保持 LUT/HDF/颗粒预览不消失。
- **CEVA-XM6 融合硬件加速（Grain + LBUF Dual-DMA & HDF v2）**：CEVA-XM6 Core 0 共存部署融合 Zf 胶片颗粒与行缓冲双 DMA（Slot 39/40）及 Ricoh 光学柔焦 HDF v2（Slot 41），大幅降低 EVF/LCD 单帧耗时。
- **稳健电源、息屏唤醒与连拍回放防护**：修复息屏半按唤醒异常关机与 NVRAM 参数丢失、`BOOT-Z8.FLAG` 息屏自动停放与安全重写、以及连拍后切回放（Pool-Switch）时的缓冲安全排空。
- **人像、双卡与字库支持**：内建人像调色插件、双卡槽路由（CFexpress / SD）与简体／繁体中文扩展字库，并完整保留重定位后的 NFP v0.5.1 四组功能（视频录制、Log 色彩、照片工具、RAW 预拍摄）。

## 存储卡部署（FENESTRA/）

构建本功能组时，输出目录会同时生成固件 `Z_8_NNNN.bin` 与配套的 `FENESTRA/` 目录（共 6 个开源运行时文件）：

- `FENESTRA/STARTUP-Z8.0`
- `FENESTRA/filmsim.wlm`
- `FENESTRA/livephoto.wlm`
- `FENESTRA/lut.wlm`
- `FENESTRA/portrait.wlm`
- `FENESTRA/slotcard.wlm`

请将 `Z_8_NNNN.bin` 与整个 `FENESTRA/` 文件夹一并复制到存储卡根目录，然后通过机身「设定菜单 › 固件版本」完成升级。如需启用 Zf 银盐颗粒，请自行准备 `ZF_GRAIN.BIN` 并放入存储卡 `FENESTRA/` 目录（本公开仓库与工具包不分发专有素材）。

## 限制与注意事项（触发条件与后果）

- **拍摄实况必须等 `◎LIVE` 保存结束再操作（防黑屏／死机／丢片）**：按快门后在 `◎LIVE` 采集后半段（约 1.5 秒）与闪烁／`Busy` 写入封装期间，**切勿立即切视频模式、反复按回放键、关机或拔卡**；强行打断 Wave5 硬件交接会丢弃本次实况 `.MOV`（及双卡副卡副本），极端情况下可能造成黑屏、回放无响应或卡死（需拔电池并触发防变砖保护）。进入取景后也请等待约 1.5 秒待 `◎LIVE` 图标常亮就绪再按快门。
- **实况画质必须含 JPEG**：纯 `.NEF` 或 `SDR/HLG HEIF`（`.HIF`）不会生成配对实况短片，请设为 `JPEG` 或 `RAW + JPEG`。
- **EVF 取景全开掉帧与卡顿**：在取景器（EVF，1280×852）下同时开启实时 3D LUT 预览 + 光学柔焦 HDF + 颗粒 + 实况照片时，单帧处理超过 16.7 ms（60 Hz）预算，EVF 会出现明显掉帧与卡顿（背屏 1024×682 基本可用）。建议 EVF 取景时关闭「取景实时预览」或关闭 HDF／颗粒中的 1–2 项。
- **实况照片 `.MOV` 掉帧与重复帧**：开启实况照片并同时叠加 3D LUT / HDF / 颗粒（尤其是 EVF 取景拍摄）时，由于 Layer 0 异步推帧与编码宽限窗失配或共享回退，导出的 `.MOV` 会出现明显掉帧与重复帧；上一张 `◎LIVE` 处于 `Busy` 保存期间连按快门仅保存静图，不附带配对实况短片。
- **先开 3D LUT 后开 HDF 的 XM6 回退**：先分配 3D LUT 工作区后再新开 HDF，若缓冲跨 512 MiB 边界将回退 ARM NEON 导致降速；在 `lut.wlm › 调试设置 › 重置预览工作区` 或重启机身即可恢复。
- **必须同时部署 `FENESTRA/` 全部 6 个开源文件到存储卡根目录（颗粒需自备 `ZF_GRAIN.BIN`）**：缺少 `.wlm` / `STARTUP-Z8.0` 会导致插件无法加载；缺少 `ZF_GRAIN.BIN` 仅颗粒不生效；停用 `.wlm` 需重启生效。
- **3D LUT 作用范围与录像挂起**：仅作用于取景预览、JPEG 与实况，14-bit `.NEF` RAW 严格 0 改动；进入视频模式自动释放预览池为 `0 B`，切回照片模式自动恢复。
- **自动包含重定位后的全部四组 NFP v0.5.1 功能**：`Pool #6` 输出槽扩展为 `0x001C2000`；当前 `V71.7-r17` 已完成 Host ASan+UBSan (72/72)、0-Q-Spill (1,549 函数)、ARM64/Unicorn (11/11) 与全系统 QEMU (72/72) 验证，尚待最终真机实测签收，刷入前请做好原厂设置备份，勿用于不可替代的工作。

---

## English

### Overview

This feature group builds on official Nikon Z8 C 3.11, includes all four relocated NFP v0.5.1 feature groups, and adds the V71.7-r17 suite:

- **Continuous Live Photo (Model 2A)**: Supports up to 4 overlapping Live captures (24 MiB L1 ring buffer with 3-tier automatic fallback), post-shutter 45 MP still deferral, and reliable EVF/LCD `◎LIVE` status HUD.
- **FilmSim & Smooth 60 fps Real-time 3D LUT Preview**: 528 KiB L2-resident pre-baked 64×64×33 YCbCr 3D LUT with ordered FIFO display cadence, spin-wait lock to prevent stock-frame flashes, and uninterrupted LUT/HDF/Grain preview during background still rendering.
- **Fused CEVA-XM6 Acceleration**: Coexisting fused Zf Film Grain + LBUF Dual-DMA (Slots 39/40) and Ricoh Optical HDF v2 (Slot 41) on CEVA-XM6 Core 0.
- **Standby/Wake & Pool-Switch Hardening**: Fixes standby half-press wake shutdown/NVRAM loss, safe `BOOT-Z8.FLAG` parking, and burst-to-playback pool-switch drain.
- **Portrait, Dual-Slot & CJK Font**: Bundled portrait plugin, dual-slot card routing, CJK extended fonts, and C64 i-menu integration alongside all four relocated NFP v0.5.1 groups.

### Card Deployment (`FENESTRA/`)

Building this group exports both `Z_8_NNNN.bin` and the `FENESTRA/` directory containing all 6 open-source runtime files (`STARTUP-Z8.0`, `filmsim.wlm`, `livephoto.wlm`, `lut.wlm`, `portrait.wlm`, `slotcard.wlm`). Copy both `Z_8_NNNN.bin` and the entire `FENESTRA/` folder to the root of your memory card before updating firmware in the Setup menu. If you want Zf film grain, supply your own `ZF_GRAIN.BIN` in `FENESTRA/` on the memory card (not distributed in this repository or toolkit).
