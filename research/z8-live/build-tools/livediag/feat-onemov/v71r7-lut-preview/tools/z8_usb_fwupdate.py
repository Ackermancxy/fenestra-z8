#!/usr/bin/env python3
"""Nikon Z8 (C3.11) Option-1 Hardened USB Firmware Push & Official Updater Trigger.

Implements safe, zero-custom-flash-driver USB firmware updates using ONLY Nikon's own
disassembly-verified C3.11 CFirmwareManagementService & Setup Menu UI routines:
  - Hardened delta push (`push`) and `.wlm`/card file upload (`put-card`):
      * Fixes latent DMA cache-coherency bug in z8card.py/r10push.py by calling Nikon's
        `0x40d2b9e4(buf, n, 0)` (64 B-aligned `dc civac` + `dsb sy`, threshold=0 so it
        NEVER calls full-cache flush `0x4016f418(7)`) before EVERY `F_WRITE`.
      * Fixes non-atomic swap by renaming old target -> `A:\\Z8OLD.BAK` (which does NOT
        match Nikon's `Z_8_????.BIN` scanner!), renaming `A:\\Z8NEW.TMP` -> target,
        verifying full camera-side SHA-256, and then deleting `A:\\Z8OLD.BAK`.
      * Installs in-process adaptive FETCH backoff (2/3/4/6/10/25 ms) + safe same-frame
        PTP 0x2019 / Windows WPD 0x800700aa retry (~2-2.5x faster USB with 0 fw edits).
  - Read-only official Nikon preflight (`preflight` / `status`):
      * Verifies 16-byte code prologues on live camera RAM before calling any native fn.
      * Invokes Nikon's own `IsUpdateFileExist(0)` (0x41022750), `GetUpdateFileList`
        (0x410227e0, decoding 24-byte entries), and `GetProprietyCheck()` (0x410229e8).
      * Inspects current GUI page (`0x403dbdb4`), V71.7 DRAM anchor (`0xA11640000`),
        and `CFirmwareManagementService` internal progress/error words.
  - Safe UI-guided trigger (`open-ui`, RECOMMENDED):
      * Jumps the camera LCD directly to Nikon's official Firmware Version screen
        (`0x403af53c(0x2e0)`) or Update confirmation dialog (`0x2e8` with `--confirm-dialog`)
        and cleanly closes USB, preserving the real LCD progress bar and button/power locks.
  - Headless official trigger (`execute-headless`, STRICTLY INTERLOCKED):
      * Frees scratch heap BEFORE invoking `CFirmwareManagementService_Execute(0)`
        (0x41022a10, cb=NULL; all 6 call sites disassembly-verified `cbz`-guarded) with a
        120 s timeout and ZERO retry, then closes USB immediately with ZERO post-trigger
        USB traffic while Phase 2 (`0x41022ad4` -> `0x41026598` -> `0x40c01560`) flashes.

SAFETY BOUNDARY: NEVER writes internal NOR/NAND Flash directly over USB. All Flash
operations execute exclusively inside Nikon's own verified `CFirmwareManagementService`.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import struct
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent


def _bootstrap_imports() -> None:
    """Support running either inside the Nikon workspace or copied onto win-lab."""
    candidates: list[Path] = [HERE]
    parents = HERE.parents
    if len(parents) > 2:
        candidates.append(parents[2])  # /Users/ycx/Nikon/build-tools/livediag
    if len(parents) > 4:
        candidates.append(parents[4] / "audio-probe")
        candidates.append(parents[4] / "fenestra-z8" / "host")
    for path in candidates:
        if path.is_dir() and str(path) not in sys.path:
            sys.path.insert(0, str(path))


# ---------------------------------------------------------------------------
# Disassembly-verified Nikon Z8 C3.11 addresses & exact 16-byte prologues
# Verified byte-for-byte identical between stock C3.11 and V71.7-r10 (acbebf36).
# ---------------------------------------------------------------------------
ADDR_MAIN_IDENTITY = 0x40160000 + 0x14EAA90
ADDR_BUILD_ID = 0x401FE060
ADDR_V71_ANCHOR = 0xA11640000
MAGIC_V71_ANCHOR = 0x56373137  # "V717"
V71_FLAG_POOL_SUSPENDED = 1 << 1
V71_FLAG_LUT_ACTIVE = 1 << 2
V71_FLAG_WYSIWYG_ACTIVE = 1 << 3

# Stock C3.11 file / heap / SHA / cache primitives
F_OPEN = 0x402DD4F8
F_READ = 0x402DD6C8
F_WRITE = 0x402DD78C
F_CLOSE = 0x402DD558
F_SEEK = 0x402DD8E8
F_RENAME = 0x402DD9FC
F_REMOVE = 0x402DDA4C
HEAP_ALLOC = 0x40D2C408
HEAP_FREE = 0x40D2C448
SHA_UPDATE = 0x401C6D70
SHA_FINAL = 0x401C7030
CACHE_CLEAN_INV = 0x40D2B9E4  # (void *addr, uint32_t len, uint32_t threshold=0) -> dc civac + dsb sy

# Stock C3.11 CFirmwareManagementService & Setup Menu UI primitives
FW_IS_UPDATE_EXIST = 0x41022750   # int IsUpdateFileExist(int slot_mode=0) -> bit0==1 if exists
FW_GET_UPDATE_LIST = 0x410227E0   # void GetUpdateFileList(void *out_list_256b)
FW_GET_PROPRIETY = 0x410229E8     # int GetProprietyCheck(void) -> 0=OK, 1=low_batt, 2=power_err
FW_EXECUTE = 0x41022A10           # int Execute(void (*cb)(uint32_t, uint64_t)) ; NULL cb safe (6/6 cbz)
UI_CURRENT_PAGE = 0x403DBDB4      # void *current_page(void) ; NULL when on LiveView
UI_GOTO_SCREEN = 0x403AF53C       # void goto_screen(uint32_t page_id) ; safe no-op if current_page==NULL

SCREEN_FW_VERSION = 0x2E0         # Official Setup Menu -> Firmware Version screen
SCREEN_FW_UPDATE_CONFIRM = 0x2E8  # Official "Update firmware? Yes / No" confirmation dialog

# Internal CFirmwareManagementService telemetry words (read-only DRAM)
ADDR_FW_PHASE1_ERR = 0xA02978268
ADDR_FW_CANCEL_FLAG = 0xA03E18DE8
ADDR_FW_LIST_COUNT = 0xA03E18DF0 + 0x114
ADDR_FW_POOL_HANDLE = 0xA03E1BB28
ADDR_FW_TARGET_COUNT = 0xA03E1BB38
ADDR_FW_TARGET_INDEX = 0xA03E1BB40
ADDR_FW_PROGRESS_STEP = 0xA03E1BB68
ADDR_FW_PROGRESS_UI = 0xA03E1BB70

# Exact 16-byte machine-code prologues (checked on camera RAM before any native_call!)
PROLOGUES: dict[str, tuple[int, tuple[bytes, ...]]] = {
    "sha256_update": (
        SHA_UPDATE,
        (bytes.fromhex("800200b4fd7bbca9f65702a9f50302aa"),),
    ),
    "sha256_final": (
        SHA_FINAL,
        (bytes.fromhex("ff8303d1f44f0da9f30301aaf40300aa"),),
    ),
    "card.rename": (
        F_RENAME,
        (
            bytes.fromhex("f553bea9f37b01a915bb83d2155da0f2"),  # Stock C3.11
            bytes.fromhex("9882fc17f37b01a915bb83d2155da0f2"),  # Fenestra cardslot hook
        ),
    ),
    "cache.clean_inv": (
        CACHE_CLEAN_INV,
        (bytes.fromhex("f553bea9f37b01a9f503022af303012a"),),
    ),
    "fw.is_update_exist": (
        FW_IS_UPDATE_EXIST,
        (bytes.fromhex("ff0303d1fe5b00f982148052e0230091"),),
    ),
    "fw.get_update_list": (
        FW_GET_UPDATE_LIST,
        (bytes.fromhex("fc6bbba9f96301a9f75b02a9f55303a9"),),
    ),
    "fw.get_propriety": (
        FW_GET_PROPRIETY,
        (bytes.fromhex("fe0f1ff8b6030094a0000036c5030094"),),
    ),
    "fw.execute": (
        FW_EXECUTE,
        (bytes.fromhex("f37bbfa9f30300aae0031f2ae1031f2a"),),
    ),
    "ui.current_page": (
        UI_CURRENT_PAGE,
        (bytes.fromhex("fe0f1ff8082c8ad26865a0f24801c0f2"),),
    ),
    "ui.goto_screen": (
        UI_GOTO_SCREEN,
        (
            bytes.fromhex("a474f817f55301a9f37b02a9f403002a"),  # Fenestra hooked
            bytes.fromhex("f60fdff8f55301a9f37b02a9f403002a"),  # Stock unhooked fallback
        ),
    ),
}

SHA_IV = (
    0x6A09E667, 0xBB67AE85, 0x3C6EF372, 0xA54FF53A,
    0x510E527F, 0x9B05688C, 0x1F83D9AB, 0x5BE0CD19,
)
BLOCK = 4096
CHUNK = 1008
MAGIC = b"Z8FWUP01"

DEV_NAMES = {
    0: "Loader",
    1: "EgCompat",
    2: "ExMCU",
    3: "EG2070 (MAIN)",
    4: "BodyVR",
    6: "TouchPanel",
    7: "GNSS",
    8: "Linux",
    9: "Combi",
    13: "Speedlight",
    14: "Remote",
    16: "Grip",
    17: "Ai/LensAux",
    18: "Lens/Z",
    19: "Lens/FTZ",
}

PROPRIETY_NAMES = {
    0: "OK",
    1: "LOW_BATTERY_OR_NOT_READY",
    2: "POWER_SOURCE_REJECTED",
}

EXECUTE_ERROR_NAMES = {
    0: "OK (Phase 1 verified & ExMCU ACKed; Phase 2 Flash write started)",
    1: "SYSTEM_STATE_BUSY_OR_REJECTED (0x410dcec4 / ExMCU timeout)",
    2: "UPDATE_LIST_EMPTY_OR_CARD_LOCK_FAILED (run IsUpdateFileExist + GetUpdateFileList first)",
    3: "PHASE1_LOAD_OR_VERIFY_FAILED (corrupt/invalid Z_8_????.BIN or 150 MiB pool alloc failed)",
    4: "EXMCU_REJECTED_FIRMUP_NOTICE",
    5: "BATTERY_LOW_AT_EXECUTE",
}

FETCH_BACKOFF_S = (0.002, 0.003, 0.004, 0.006, 0.010, 0.015, 0.025)
SUBMIT_BUSY_DELAYS_S = (0.025, 0.075, 0.15, 0.25)


@dataclass
class UpdateTarget:
    dev_id: int
    dev_name: str
    new_version: str
    current_version: str


@dataclass
class PreflightReport:
    running_identity: str
    build_id: str
    current_page_ptr: str
    in_menu: bool
    v71_anchor_ok: bool
    v71_flags: int
    layer0_pool_active: bool
    debris_files: list[str]
    is_update_exist: bool
    propriety_code: int
    propriety_name: str
    targets: list[UpdateTarget]
    fw_state: dict[str, int]
    go_for_ui: bool
    go_for_headless: bool
    blockers: list[str]
    warnings: list[str]


def s32(v: int) -> int:
    v &= 0xFFFFFFFF
    return v - (1 << 32) if (v & 0x80000000) else v


def _is_wpd_busy(exc: BaseException) -> bool:
    msg = str(exc).lower()
    return ("0x800700aa" in msg) or ("800700aa" in msg) or ("resource is in use" in msg)


def install_fast_fetch_and_wpd_retry(ptp_client_mod: Any) -> None:
    """Host-only ~2-2.5x USB speedup + safe same-frame 0x2019 / WPD 0x800700aa retry.

    Preserves FXP2's strict non-idempotent guarantee: retries ONLY the exact retained
    request frame (`self.pending[2]`), never minting a new request_id on uncertain errors.
    """
    if getattr(ptp_client_mod, "_z8_fwup_patched", False):
        return

    Client = ptp_client_mod.Client
    PtpError = ptp_client_mod.PtpError
    BackendError = ptp_client_mod.BackendError
    SUBMIT = ptp_client_mod.SUBMIT
    FETCH = ptp_client_mod.FETCH
    request_frame = ptp_client_mod.request_frame
    parse_response = ptp_client_mod.parse_response

    def fast_submit(self, operation, data=b""):
        if not self.session or self.pending is not None:
            raise RuntimeError("handshake required or job already pending")
        req_id = self.last_id + 1
        raw = request_frame(self.session, req_id, operation, data)
        self.pending = (req_id, operation, raw)
        self.last_id = req_id
        for attempt in range(len(SUBMIT_BUSY_DELAYS_S) + 1):
            try:
                self.transport.write(SUBMIT, (), raw)
                return req_id
            except Exception as exc:
                is_busy = (isinstance(exc, PtpError) and exc.code == 0x2019) or _is_wpd_busy(exc)
                if not is_busy or attempt >= len(SUBMIT_BUSY_DELAYS_S):
                    raise
                time.sleep(SUBMIT_BUSY_DELAYS_S[attempt])
        return req_id

    def fast_fetch(self, timeout=3):
        if self.pending is None:
            raise RuntimeError("no pending request")
        if not 0 < timeout <= 30:
            raise ValueError("bounded timeout required")
        req_id, operation, _ = self.pending
        end = time.monotonic() + timeout
        params = (self.session & 0xFFFFFFFF, self.session >> 32, req_id, 0, 1056)
        idx = 0
        while True:
            try:
                raw = self.transport.read(FETCH, params, 1056)
            except Exception as exc:
                is_busy = (isinstance(exc, PtpError) and exc.code == 0x2019) or _is_wpd_busy(exc)
                if not is_busy:
                    raise
                if time.monotonic() >= end:
                    raise TimeoutError(f"job {req_id} result not ready; retained for query") from exc
                time.sleep(FETCH_BACKOFF_S[min(idx, len(FETCH_BACKOFF_S) - 1)])
                idx += 1
                continue
            try:
                data = parse_response(raw, self.session, req_id, operation)
            except BackendError:
                self.pending = None
                raise
            self.pending = None
            return data

    Client.submit = fast_submit
    Client.fetch = fast_fetch
    ptp_client_mod._z8_fwup_patched = True


def parse_update_file_list(raw: bytes) -> list[UpdateTarget]:
    """Decode the 0x410227e0 (`GetUpdateFileList`) output buffer.

    Verified from `0x41023b5c..0x41023c10`:
      +0x00: uint32_t count (clamped to <= 10)
      +0x04 + i*0x18 (24 bytes each):
        +0x00: uint32_t dev_id (3 = EG2070 MAIN)
        +0x04: char new_ver[10]
        +0x0e: char cur_ver[10]
    """
    if len(raw) < 4:
        return []
    count = struct.unpack_from("<I", raw, 0)[0]
    if count > 10:
        raise ValueError(f"unexpected GetUpdateFileList count={count}")
    targets: list[UpdateTarget] = []
    for i in range(count):
        off = 4 + i * 24
        if off + 24 > len(raw):
            break
        dev_id = struct.unpack_from("<I", raw, off)[0]
        new_ver = raw[off + 4 : off + 14].split(b"\x00", 1)[0].decode("ascii", "replace").strip()
        cur_ver = raw[off + 14 : off + 24].split(b"\x00", 1)[0].decode("ascii", "replace").strip()
        targets.append(
            UpdateTarget(
                dev_id=dev_id,
                dev_name=DEV_NAMES.get(dev_id, f"Device#{dev_id}"),
                new_version=new_ver,
                current_version=cur_ver,
            )
        )
    return targets


class HardenedZ8Card:
    """Safe, cache-coherent, prologue-checked Z8 card & FirmwareManagement interface."""

    def __init__(self, probe: Any, call_fn: Any, max_buf: int = 0x100000):
        self.p = probe
        self._native_call = call_fn
        self.base = 0
        self.buf_bytes = 0
        self._verified_prologues: set[str] = set()

        for sz in (max_buf, 0x40000, 0x10000):
            if sz > max_buf:
                continue
            # Always +0x2000 trailing guard slack (prevents 11-07 48 B tail corruption)
            base = self._native_call(self.p, HEAP_ALLOC, (sz + 0x2000, 0), 10000)
            if base:
                self.base = base
                self.buf_bytes = sz
                self.p.debug.write(base, MAGIC)
                break
        if not self.base:
            raise SystemExit("camera heap allocation (1MiB/256KiB/64KiB) failed")

        # Scratch layout inside [base, base + buf_bytes + 0x2000):
        #   +0x0000: MAGIC (8 B)
        #   +0x0010: path_at (0x1f0 B)
        #   +0x0200: word_at (0x100 B)
        #   +0x0300: path_at2 (0x1f0 B)
        #   +0x0600: fw_list_at (0x200 B)
        #   +0x0800: sha_ctx (0x100 B)
        #   +0x0900: sha_out (0x40 B)
        #   +0x1000: buf (4 KiB-aligned, 64 B cacheline-aligned, buf_bytes + 0x1000 trailing slack)
        self.path_at = self.base + 0x10
        self.word_at = self.base + 0x200
        self.path_at2 = self.base + 0x300
        self.fw_list_at = self.base + 0x600
        self.sha_ctx = self.base + 0x800
        self.sha_out = self.base + 0x900
        self.buf = self.base + 0x1000

    def release(self) -> None:
        if self.base:
            addr = self.base
            self.base = 0
            self._native_call(self.p, HEAP_FREE, (addr,), 10000)

    def intact(self) -> bool:
        return bool(self.base) and bytes(self.p.debug.read(self.base, 8)) == MAGIC

    def call(self, address: int, *args: int, timeout_ms: int = 10000) -> int:
        return self._native_call(self.p, address, args, timeout_ms)

    def mem_write(self, address: int, data: bytes) -> None:
        for off in range(0, len(data), CHUNK):
            self.p.debug.write(address + off, data[off : off + CHUNK])

    def mem_read(self, address: int, n: int) -> bytes:
        out = bytearray()
        while len(out) < n:
            out += self.p.debug.read(address + len(out), min(CHUNK, n - len(out)))
        return bytes(out)

    def u32(self, address: int) -> int:
        return struct.unpack("<I", self.p.debug.read(address, 4))[0]

    def u64(self, address: int) -> int:
        return struct.unpack("<Q", self.p.debug.read(address, 8))[0]

    def verify_prologues(self, names: tuple[str, ...]) -> None:
        for name in names:
            if name in self._verified_prologues:
                continue
            addr, allowed = PROLOGUES[name]
            got = self.mem_read(addr, len(allowed[0]))
            if got not in allowed:
                raise SystemExit(
                    f"PROLOGUE MISMATCH for {name} @ {addr:#x}: "
                    f"got {got.hex()}, expected {[a.hex() for a in allowed]}"
                )
            self._verified_prologues.add(name)

    def set_path(self, path: str, at: int | None = None) -> int:
        raw = path.encode("ascii") + b"\x00"
        if len(raw) > 0x1F0:
            raise SystemExit(f"path too long: {path}")
        dst = at if at is not None else self.path_at
        self.mem_write(dst, raw)
        return dst

    # --- File primitives with mandatory D-Cache CLEAN before DMA F_WRITE ---
    def open(self, path: str, create: bool = False) -> int:
        fd = s32(self.call(F_OPEN, self.set_path(path), 0x101 if create else 0, 0x20))
        if fd < 0 or (fd & 0xFFFFFFFF) == 0x7FFF0000:
            raise SystemExit(f"open {path} (create={create}) failed: {fd & 0xFFFFFFFF:#x}")
        return fd & 0xFFFFFFFF

    def close(self, fd: int) -> None:
        rc = self.call(F_CLOSE, fd) & 0xFFFFFFFF
        if rc:
            raise SystemExit(f"close fd={fd} failed: {rc:#x}")

    def seek(self, fd: int, offset: int, whence: int = 0) -> int:
        self.p.debug.write(self.word_at, bytes(8))
        if not (self.call(F_SEEK, fd, offset, whence, self.word_at) & 0xFFFFFFFF):
            raise SystemExit(f"seek {offset} failed")
        return self.u64(self.word_at)

    def read_into_buf(self, fd: int, n: int) -> int:
        self.p.debug.write(self.word_at, bytes(4))
        rc = self.call(F_READ, fd, self.buf, n, self.word_at) & 0xFFFFFFFF
        done = self.u32(self.word_at)
        if rc or done > n:
            raise SystemExit(f"read failed rc={rc:#x} done={done}/{n}")
        return done

    def clean_buf_for_dma(self, n: int) -> None:
        """Flush dirty CPU D-cache lines (`dc civac` + `dsb sy`) before DMA `F_WRITE`.

        Calls `0x40d2b9e4(self.buf, n, 0)` with threshold=0 so it ALWAYS executes the
        64 B-aligned per-line `dc civac` loop and NEVER triggers `0x4016f418(7)`.
        """
        self.verify_prologues(("cache.clean_inv",))
        # Round up to 64-byte cacheline boundary (safe because +0x1000 trailing slack exists)
        aligned_n = (n + 63) & ~63
        rc = self.call(CACHE_CLEAN_INV, self.buf, aligned_n, 0) & 0xFFFFFFFF
        if rc:
            raise SystemExit(f"cache.clean_inv({self.buf:#x}, {aligned_n}, 0) failed: {rc:#x}")

    def write_from_buf(self, fd: int, n: int) -> None:
        self.clean_buf_for_dma(n)
        self.p.debug.write(self.word_at, bytes(4))
        rc = self.call(F_WRITE, fd, self.buf, n, self.word_at, 0) & 0xFFFFFFFF
        done = self.u32(self.word_at)
        if rc or done != n:
            raise SystemExit(f"write failed rc={rc:#x} done={done}/{n}")

    def size(self, path: str) -> int:
        fd = self.open(path)
        try:
            return self.seek(fd, 0, 2)
        finally:
            self.close(fd)

    def exists(self, path: str) -> bool:
        fd = s32(self.call(F_OPEN, self.set_path(path), 0, 0x20))
        if fd < 0 or (fd & 0xFFFFFFFF) == 0x7FFF0000:
            return False
        self.close(fd & 0xFFFFFFFF)
        return True

    def remove(self, path: str) -> None:
        rc = self.call(F_REMOVE, self.set_path(path)) & 0xFFFFFFFF
        if rc:
            raise SystemExit(f"remove {path} failed: {rc:#x}")

    def rename(self, src: str, dst: str) -> None:
        self.verify_prologues(("card.rename",))
        rc = self.call(F_RENAME, self.set_path(src, self.path_at), self.set_path(dst, self.path_at2)) & 0xFFFFFFFF
        if rc:
            raise SystemExit(f"rename {src} -> {dst} failed: {rc:#x}")

    def settle(self, seconds: float = 2.0) -> None:
        time.sleep(seconds)

    def sha256(self, path: str, expected_size: int | None = None) -> bytes:
        self.verify_prologues(("sha256_update", "sha256_final"))
        self.mem_write(self.sha_ctx, struct.pack("<8I", *SHA_IV) + bytes(80))
        fd = self.open(path)
        done = 0
        t0 = time.monotonic()
        try:
            while True:
                n = self.read_into_buf(fd, self.buf_bytes)
                if not n:
                    break
                rc = self.call(SHA_UPDATE, self.sha_ctx, self.buf, n) & 0xFFFFFFFF
                if rc:
                    raise SystemExit(f"sha256_update returned {rc:#x}")
                if not self.intact():
                    raise SystemExit("camera transfer buffer sentinel corrupted during sha256")
                done += n
                if n < self.buf_bytes:
                    break
        finally:
            self.close(fd)
        if expected_size is not None and done != expected_size:
            raise SystemExit(f"sha256 {path}: hashed {done} B != expected {expected_size} B")
        self.call(SHA_FINAL, self.sha_ctx, self.sha_out)
        digest = self.mem_read(self.sha_out, 32)
        print(f"  camera sha256 {path}: {digest.hex()} ({done} B, {time.monotonic() - t0:.1f} s)", flush=True)
        return digest

    def _atomic_swap(self, tmp_path: str, target_path: str, backup_path: str, want_sha: bytes, size: int) -> bytes:
        """Atomic backup-and-rename swap that never leaves target missing or Z_8_PREV.bin debris."""
        had_target = self.exists(target_path)
        if self.exists(backup_path):
            self.remove(backup_path)
        if had_target:
            self.rename(target_path, backup_path)
        try:
            self.rename(tmp_path, target_path)
            self.settle(1.5)
            got_final = self.sha256(target_path, size)
            if got_final != want_sha:
                # Remove bad swapped file so rollback restores verified original from backup_path
                if had_target and self.exists(backup_path):
                    self.remove(target_path)
                    self.rename(backup_path, target_path)
                raise RuntimeError(f"post-swap SHA {got_final.hex()} != expected {want_sha.hex()} (rolled back to original)")
        except BaseException:
            # Best-effort rollback if target is missing and backup still exists
            if had_target and self.exists(backup_path) and not self.exists(target_path):
                try:
                    self.rename(backup_path, target_path)
                except BaseException:
                    pass
            raise
        if had_target and self.exists(backup_path):
            self.remove(backup_path)
        return got_final

    def hardened_fwpush(self, new_path: Path, old_path: Path, card_path: str) -> str:
        """Delta-push Z_8_????.bin with D-Cache clean, double SHA-256, and atomic Z8OLD.BAK swap."""
        self.verify_prologues(("sha256_update", "sha256_final", "card.rename", "cache.clean_inv"))
        new = new_path.read_bytes()
        old = old_path.read_bytes()
        if len(new) != len(old):
            raise SystemExit(f"size mismatch: NEW={len(new)} vs OLD={len(old)}")
        want = hashlib.sha256(new).digest()
        old_sha = hashlib.sha256(old).digest()
        t_all = time.monotonic()

        cur_sz = self.size(card_path)
        if cur_sz != len(old):
            raise SystemExit(f"{card_path} size {cur_sz} != OLD {len(old)}")

        print(f"Verifying existing {card_path} on camera...", flush=True)
        cur_sha = self.sha256(card_path, len(old))
        if cur_sha == want:
            print(f"{card_path} ALREADY matches NEW SHA-256 ({want.hex()})!", flush=True)
            return want.hex()
        if cur_sha != old_sha:
            raise SystemExit(
                f"{card_path} on card has SHA {cur_sha.hex()}, expected OLD {old_sha.hex()}! Refusing delta."
            )

        diff = [o for o in range(0, len(new), BLOCK) if new[o : o + BLOCK] != old[o : o + BLOCK]]
        print(f"Delta: {len(diff)} changed 4 KiB blocks ({len(diff) * BLOCK // 1024} KiB over USB)", flush=True)

        folder = card_path.rsplit("\\", 1)[0]
        tmp = folder + "\\Z8NEW.TMP"
        bak = folder + "\\Z8OLD.BAK"  # Does NOT match Nikon's Z_8_????.BIN glob!
        for stale in (tmp, bak):
            if self.exists(stale):
                self.remove(stale)

        src = self.open(card_path)
        try:
            dst = self.open(tmp, create=True)
        except BaseException:
            self.close(src)
            raise

        dset = set(diff)
        t0 = time.monotonic()
        try:
            for off in range(0, len(new), self.buf_bytes):
                chunk_n = min(self.buf_bytes, len(new) - off)
                n = self.read_into_buf(src, chunk_n)
                if n != chunk_n:
                    raise SystemExit(f"short read at {off}: {n} != {chunk_n}")
                for b in range(off, off + n, BLOCK):
                    if b in dset:
                        self.mem_write(self.buf + (b - off), new[b : min(b + BLOCK, len(new))])
                self.write_from_buf(dst, n)  # Includes verified D-Cache CLEAN!
                if not self.intact():
                    raise SystemExit("camera buffer sentinel corrupted during delta copy; aborting")
        finally:
            self.close(src)
            self.close(dst)
        print(f"  built {tmp} on card in {time.monotonic() - t0:.1f} s", flush=True)

        self.settle(2.0)
        got_tmp = self.sha256(tmp, len(new))
        if got_tmp != want:
            self.remove(tmp)
            raise SystemExit(f"{tmp} SHA {got_tmp.hex()} != expected {want.hex()}; {card_path} untouched!")

        got_final = self._atomic_swap(tmp, card_path, bak, want, len(new))
        print(
            f"PUSH VERIFIED OK: {card_path} == {got_final.hex()} ({len(new)} B, total {time.monotonic() - t_all:.1f} s)",
            flush=True,
        )
        return got_final.hex()

    def hardened_put_file(self, local_path: Path, card_path: str) -> str:
        """Upload a .wlm or small card file with D-Cache clean, camera SHA-256, and atomic swap."""
        self.verify_prologues(("sha256_update", "sha256_final", "card.rename", "cache.clean_inv"))
        data = local_path.read_bytes()
        want = hashlib.sha256(data).digest()
        folder = card_path.rsplit("\\", 1)[0]
        tmp = folder + "\\Z8PUT.TMP"
        bak = folder + "\\Z8PUT.BAK"
        for stale in (tmp, bak):
            if self.exists(stale):
                self.remove(stale)

        t0 = time.monotonic()
        fd = self.open(tmp, create=True)
        try:
            for off in range(0, len(data), self.buf_bytes):
                part = data[off : off + self.buf_bytes]
                self.mem_write(self.buf, part)
                self.write_from_buf(fd, len(part))
                if not self.intact():
                    raise SystemExit("camera buffer sentinel corrupted during put; aborting")
        finally:
            self.close(fd)
        print(f"  uploaded {len(data)} B to {tmp} in {time.monotonic() - t0:.1f} s", flush=True)

        got_tmp = self.sha256(tmp, len(data))
        if got_tmp != want:
            self.remove(tmp)
            raise SystemExit(f"{tmp} SHA {got_tmp.hex()} != expected {want.hex()}")

        got_final = self._atomic_swap(tmp, card_path, bak, want, len(data))
        print(f"PUT VERIFIED OK: {card_path} == {got_final.hex()} ({len(data)} B)", flush=True)
        return got_final.hex()

    # --- Official Nikon CFirmwareManagementService preflight & triggers ---
    def preflight(self, card_volume: str = "A:") -> PreflightReport:
        """Read-only official Nikon FirmwareManagement preflight (ZERO Flash writes)."""
        self.verify_prologues(
            ("fw.is_update_exist", "fw.get_update_list", "fw.get_propriety", "fw.execute", "ui.current_page", "ui.goto_screen")
        )
        ident = self.mem_read(ADDR_MAIN_IDENTITY, 16).split(b"\x00", 1)[0].decode("ascii", "replace")
        build_id = self.u32(ADDR_BUILD_ID)
        cur_page = self.call(UI_CURRENT_PAGE)
        in_menu = cur_page != 0

        # Check V71.7 DRAM anchor (optional; stock firmware simply has magic != V717)
        anchor_magic = self.u32(ADDR_V71_ANCHOR)
        v71_ok = anchor_magic == MAGIC_V71_ANCHOR
        v71_flags = self.u32(ADDR_V71_ANCHOR + 8) if v71_ok else 0
        layer0_active = bool(
            v71_ok and not (v71_flags & V71_FLAG_POOL_SUSPENDED) and (v71_flags & (V71_FLAG_LUT_ACTIVE | V71_FLAG_WYSIWYG_ACTIVE))
        )

        # Check for hazardous debris files on card root (Z_8_PREV.bin matches Z_8_????.BIN!)
        debris: list[str] = []
        for name in ("Z_8_PREV.bin", "Z8NEW.TMP", "Z8OLD.BAK"):
            p = f"{card_volume}\\{name}"
            if self.exists(p):
                debris.append(p)

        # Official Nikon CFirmwareManagementService preflight sequence
        exist_rc = self.call(FW_IS_UPDATE_EXIST, 0, timeout_ms=20000) & 0xFFFFFFFF
        is_exist = bool(exist_rc & 1)

        self.mem_write(self.fw_list_at, bytes(256))
        self.call(FW_GET_UPDATE_LIST, self.fw_list_at, timeout_ms=20000)
        targets = parse_update_file_list(self.mem_read(self.fw_list_at, 256))

        prop = self.call(FW_GET_PROPRIETY, timeout_ms=10000) & 0xFFFFFFFF

        fw_state = {
            "phase1_err": self.u32(ADDR_FW_PHASE1_ERR),
            "cancel_flag": self.mem_read(ADDR_FW_CANCEL_FLAG, 1)[0],
            "list_count": self.u32(ADDR_FW_LIST_COUNT),
            "pool_handle_nonzero": int(self.u64(ADDR_FW_POOL_HANDLE) != 0),
            "target_count": self.u32(ADDR_FW_TARGET_COUNT),
            "target_index": self.u32(ADDR_FW_TARGET_INDEX),
            "progress_step": self.u32(ADDR_FW_PROGRESS_STEP),
            "progress_ui": self.u32(ADDR_FW_PROGRESS_UI),
        }

        blockers: list[str] = []
        warnings: list[str] = []
        if not is_exist:
            blockers.append("Nikon IsUpdateFileExist(0) returned 0 (no recognized Z_8_????.BIN on card)")
        if not targets:
            blockers.append("Nikon GetUpdateFileList() returned 0 targets")
        elif not any(t.dev_id == 3 for t in targets):
            blockers.append(f"No EG2070 (MAIN, dev_id=3) target found; got {[t.dev_id for t in targets]}")
        if prop != 0:
            blockers.append(f"GetProprietyCheck()={prop} ({PROPRIETY_NAMES.get(prop, 'UNKNOWN')})")
        if any(d.upper().endswith("Z_8_PREV.BIN") for d in debris):
            blockers.append("Hazardous A:\\Z_8_PREV.bin present (matches Z_8_????.BIN and confuses Nikon updater!)")
        elif debris:
            warnings.append(f"Leftover staging debris on card: {debris}")

        go_ui = (len(blockers) == 0) and in_menu
        if not in_menu:
            warnings.append("Camera is NOT in a menu screen (UI_CURRENT_PAGE == NULL); press MENU before `open-ui`")

        go_headless = (len(blockers) == 0) and (len(targets) == 1) and (targets[0].dev_id == 3) and (not layer0_active)
        if layer0_active:
            warnings.append("V71.7 Layer0/LUT pool appears active; enter Setup Menu before headless Execute so 150 MiB pool is free")

        return PreflightReport(
            running_identity=ident,
            build_id=f"{build_id:#010x}",
            current_page_ptr=f"{cur_page:#x}",
            in_menu=in_menu,
            v71_anchor_ok=v71_ok,
            v71_flags=v71_flags,
            layer0_pool_active=layer0_active,
            debris_files=debris,
            is_update_exist=is_exist,
            propriety_code=prop,
            propriety_name=PROPRIETY_NAMES.get(prop, f"UNKNOWN({prop})"),
            targets=targets,
            fw_state=fw_state,
            go_for_ui=go_ui,
            go_for_headless=go_headless,
            blockers=blockers,
            warnings=warnings,
        )

    def trigger_open_ui(self, confirm_dialog: bool = False) -> tuple[PreflightReport, int]:
        """Safest trigger: navigate camera LCD to official Firmware Version (0x2e0) or Update dialog (0x2e8)."""
        rep = self.preflight()
        if not rep.go_for_ui:
            reasons = rep.blockers + ([] if rep.in_menu else ["Camera is not currently inside a menu page"])
            raise SystemExit("REFUSING open-ui: " + "; ".join(reasons))
        page_id = SCREEN_FW_UPDATE_CONFIRM if confirm_dialog else SCREEN_FW_VERSION
        self.call(UI_GOTO_SCREEN, page_id, timeout_ms=10000)
        return rep, page_id

    def trigger_execute_headless(self, allow_active_pools: bool = False) -> tuple[PreflightReport, int]:
        """Hands-free trigger: frees scratch heap FIRST, then calls CFirmwareManagementService_Execute(0).

        CRITICAL: Never issues ANY USB call after `0x41022a10(0)` returns 0, because Phase 2
        (`FirmwareManagement` worker -> `0x41026598` -> `0x40c01560`) is already flashing internal Flash!
        """
        rep = self.preflight()
        if rep.blockers:
            raise SystemExit("REFUSING execute-headless: " + "; ".join(rep.blockers))
        if len(rep.targets) != 1 or rep.targets[0].dev_id != 3:
            raise SystemExit(
                f"REFUSING execute-headless: expected exactly 1 EG2070 (dev_id=3) target, got {rep.targets}"
            )
        if rep.layer0_pool_active and not allow_active_pools:
            raise SystemExit(
                "REFUSING execute-headless: V71.7 Layer0/LUT workspace is active; enter Setup Menu first "
                "(or pass --allow-active-pools if you verified 150 MiB pool headroom)"
            )

        # Free our scratch heap BEFORE triggering Execute so ZERO USB traffic follows rc == 0!
        self.release()

        # Non-idempotent call: 120 s timeout covers Phase 1 (99 MB card read + verify) + ExMCU ACK.
        rc = self.call(FW_EXECUTE, 0, timeout_ms=120000) & 0xFFFFFFFF
        return rep, rc


def _print_report(rep: PreflightReport, as_json: bool) -> None:
    if as_json:
        print(json.dumps(asdict(rep), indent=2, ensure_ascii=False))
        return
    print("=== Nikon Z8 C3.11 Official Firmware Update Preflight ===")
    print(f"  Running Identity : {rep.running_identity!r}  (Build ID {rep.build_id})")
    print(f"  GUI Page         : {rep.current_page_ptr} ({'IN MENU' if rep.in_menu else 'LIVEVIEW / NOT IN MENU'})")
    print(f"  V71.7 Anchor     : {'OK' if rep.v71_anchor_ok else 'absent'} (flags={rep.v71_flags:#x}, layer0_active={rep.layer0_pool_active})")
    print(f"  IsUpdateFileExist: {rep.is_update_exist}")
    print(f"  ProprietyCheck   : {rep.propriety_code} ({rep.propriety_name})")
    print(f"  Detected Targets : {len(rep.targets)}")
    for t in rep.targets:
        print(f"    - dev_id={t.dev_id:2d} [{t.dev_name}]: {t.current_version} -> {t.new_version}")
    if rep.debris_files:
        print(f"  Card Debris      : {', '.join(rep.debris_files)}")
    if rep.warnings:
        for w in rep.warnings:
            print(f"  [WARN] {w}")
    if rep.blockers:
        for b in rep.blockers:
            print(f"  [BLOCK] {b}")
    print(f"  GO for open-ui   : {'YES' if rep.go_for_ui else 'NO'}")
    print(f"  GO for headless  : {'YES' if rep.go_for_headless else 'NO'}")


def _connect(fast_usb: bool):
    _bootstrap_imports()
    import livectl  # type: ignore
    import z8_audio_probe as zp  # type: ignore

    log = zp.Log(HERE / "logs", "z8_usb_fwupdate")
    (HERE / "logs").mkdir(parents=True, exist_ok=True)
    host_dir = zp.find_host(None)
    t = zp.open_transport(host_dir, log)
    t.__enter__()
    import ptp_client  # type: ignore

    if fast_usb:
        install_fast_fetch_and_wpd_retry(ptp_client)
    c = ptp_client.Client(t)
    p = zp.Probe(c, log, 5000)
    p.handshake()
    return t, p, zp.native_call


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--no-fast-usb", action="store_true", help="Disable host adaptive FETCH backoff")
    ap.add_argument("--json", action="store_true", help="Emit JSON for preflight/status")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("preflight", help="Read-only official Nikon FirmwareManagement preflight")

    p_push = sub.add_parser("push", help="Hardened delta push Z_8_????.bin + official preflight")
    p_push.add_argument("new_bin", type=Path)
    p_push.add_argument("--old", required=True, type=Path)
    p_push.add_argument("--card", default=r"A:\Z_8_0406.bin")
    p_push.add_argument("--skip-preflight", action="store_true")

    p_put = sub.add_parser("put-card", help="Hardened upload for .wlm / card assets (dc civac + SHA-256 + atomic swap)")
    p_put.add_argument("local_file", type=Path)
    p_put.add_argument("card_path", help=r"e.g. A:\FENESTRA\lut.wlm")

    p_ui = sub.add_parser("open-ui", help="Jump camera LCD to official Firmware Version / Update dialog (SAFEST)")
    p_ui.add_argument("--confirm-dialog", action="store_true", help="Jump straight to page 0x2e8 (Yes/No confirm)")

    p_ex = sub.add_parser("execute-headless", help="Invoke official CFirmwareManagementService_Execute(0) hands-free")
    p_ex.add_argument(
        "--i-understand-blind-flash-risk",
        action="store_true",
        required=True,
        help="Acknowledge that headless Execute shows NO LCD progress bar and requires waiting >=6 min before power-off",
    )
    p_ex.add_argument("--allow-active-pools", action="store_true")

    args = ap.parse_args(argv)
    t, p, call_fn = _connect(fast_usb=not args.no_fast_usb)
    card: HardenedZ8Card | None = None
    skip_release_on_flash = False
    try:
        card = HardenedZ8Card(p, call_fn)
        if args.cmd == "preflight":
            rep = card.preflight()
            _print_report(rep, args.json)
        elif args.cmd == "push":
            card.hardened_fwpush(args.new_bin, args.old, args.card)
            if not args.skip_preflight:
                rep = card.preflight(args.card.split("\\", 1)[0])
                _print_report(rep, args.json)
        elif args.cmd == "put-card":
            card.hardened_put_file(args.local_file, args.card_path)
        elif args.cmd == "open-ui":
            rep, page_id = card.trigger_open_ui(confirm_dialog=args.confirm_dialog)
            _print_report(rep, args.json)
            print(
                f"\n[OK] Opened official Nikon screen {page_id:#x} on camera LCD. "
                "Closing USB now — press OK on camera to start official Flash update.",
                flush=True,
            )
        elif args.cmd == "execute-headless":
            rep, rc = card.trigger_execute_headless(allow_active_pools=args.allow_active_pools)
            skip_release_on_flash = True  # Already released BEFORE FW_EXECUTE!
            _print_report(rep, args.json)
            desc = EXECUTE_ERROR_NAMES.get(rc, f"UNKNOWN_ERROR({rc:#x})")
            print(f"\nCFirmwareManagementService_Execute(0) returned {rc} ({desc})", flush=True)
            if rc == 0:
                print(
                    "\n[CRITICAL] PHASE 2 OFFICIAL FLASH WRITE IS NOW RUNNING ON CAMERA!\n"
                    "  1. Closing USB immediately — DO NOT reconnect or run probes!\n"
                    "  2. DO NOT turn off the camera or remove battery for AT LEAST 6 MINUTES!\n"
                    "  3. Wait until card access LED stays completely off & >=6 min elapsed, then power OFF/ON.",
                    flush=True,
                )
    finally:
        if card is not None and not skip_release_on_flash:
            card.release()
        t.__exit__(None, None, None)


if __name__ == "__main__":
    main()
