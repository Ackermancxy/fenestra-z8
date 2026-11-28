#!/usr/bin/env python3
"""Offline verification suite for z8_usb_fwupdate.py (no physical camera required).

Verifies:
  1. Every pinned C3.11 address & 16-byte prologue in PROLOGUES matches BOTH real
     stock-pool (`pool-919a6545.main`) AND V71.7-r10 (`final/main.main`) binaries.
  2. `HardenedZ8Card.hardened_fwpush()` calls `0x40d2b9e4(buf, aligned_n, 0)` BEFORE
     every `F_WRITE`, verifies double SHA-256, swaps via `Z8OLD.BAK` (never `Z_8_PREV.bin`),
     and cleans up all staging files (plus rollback on post-swap mismatch).
  3. `HardenedZ8Card.hardened_put_file()` enforces cache clean + camera SHA-256 + atomic swap.
  4. `preflight()` accurately decodes `GetUpdateFileList` 24-byte entries, `GetProprietyCheck`,
     `UI_CURRENT_PAGE`, V71.7 anchor flags, and `Z_8_PREV.bin` debris blocker.
  5. `trigger_open_ui()` refuses on LiveView (`current_page == 0`) and calls `0x403af53c(0x2e0/0x2e8)`
     when in menu.
  6. `trigger_execute_headless()` frees heap BEFORE calling `0x41022a10(0)` with `timeout_ms=120000`
     and issues ZERO USB native calls after `0x41022a10(0)` returns 0.
  7. Adaptive host FETCH backoff & WPD `0x800700aa` safe same-frame retry never mint a new req_id.
"""
from __future__ import annotations

import hashlib
import struct
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
import z8_usb_fwupdate as fwup  # noqa: E402

ROOT = TOOLS.parents[4]  # /Users/ycx/Nikon
STOCK_MAIN = ROOT / "build-tools/pool/pool-919a6545.main"
R10_MAIN = TOOLS.parent / "final/main.main"


class MockDebug:
    def __init__(self, mem: dict[int, bytearray]):
        self.mem = mem
        self.writes: list[tuple[int, int]] = []

    def _find(self, addr: int, n: int) -> tuple[bytearray, int]:
        for base, buf in self.mem.items():
            if base <= addr and addr + n <= base + len(buf):
                return buf, addr - base
        raise KeyError(f"unmapped mock RAM read/write @ {addr:#x} (+{n})")

    def read(self, addr: int, n: int) -> bytes:
        buf, off = self._find(addr, n)
        return bytes(buf[off : off + n])

    def write(self, addr: int, data: bytes) -> None:
        buf, off = self._find(addr, len(data))
        buf[off : off + len(data)] = data
        self.writes.append((addr, len(data)))


class MockCamera:
    def __init__(self, card_files: dict[str, bytes]):
        self.mem: dict[int, bytearray] = {
            0x40160000 + 0x14EAA90: bytearray(b"04.06.p0\x00\x00\x00\x00\x00\x00\x00\x00"),
            fwup.ADDR_BUILD_ID: bytearray(struct.pack("<I", 0x5FB35273)),
            fwup.ADDR_V71_ANCHOR: bytearray(struct.pack("<4I", fwup.MAGIC_V71_ANCHOR, 1, fwup.V71_FLAG_POOL_SUSPENDED, 0)),
            fwup.ADDR_FW_PHASE1_ERR: bytearray(16),
            fwup.ADDR_FW_CANCEL_FLAG: bytearray(0x200),
            fwup.ADDR_FW_POOL_HANDLE: bytearray(0x80),
        }
        # Populate exact verified prologues into mock ROM
        for name, (addr, allowed) in fwup.PROLOGUES.items():
            self.mem[addr] = bytearray(allowed[0])

        self.debug = MockDebug(self.mem)
        self.heap_next = 0xA10000000
        self.allocs: dict[int, int] = {}
        self.freed: set[int] = set()
        self.files: dict[str, bytearray] = {k.upper(): bytearray(v) for k, v in card_files.items()}
        self.fds: dict[int, tuple[str, int, bool]] = {}
        self.next_fd = 1
        self.sha_states: dict[int, Any] = {}
        self.cleaned_ranges: list[tuple[int, int, int]] = []
        self.last_cleaned_buf: tuple[int, int] | None = None
        self.calls: list[tuple[int, tuple[int, ...], int]] = []

        # Controllable camera state
        self.current_page = 0xA032C1000
        self.propriety_code = 0
        self.execute_rc = 0
        self.corrupt_after_rename = False

    def _cstr(self, addr: int) -> str:
        raw = bytearray()
        for i in range(0x1F0):
            b = self.debug.read(addr + i, 1)[0]
            if b == 0:
                break
            raw.append(b)
        return raw.decode("ascii")

    def native_call(self, _probe, addr: int, args: tuple[int, ...], timeout_ms: int = 10000) -> int:
        self.calls.append((addr, args, timeout_ms))

        if addr == fwup.HEAP_ALLOC:
            sz = args[0]
            base = self.heap_next
            self.heap_next += (sz + 0xFFFF) & ~0xFFFF
            self.mem[base] = bytearray(sz)
            self.allocs[base] = sz
            return base

        if addr == fwup.HEAP_FREE:
            base = args[0]
            assert base in self.allocs and base not in self.freed, f"bad free {base:#x}"
            self.freed.add(base)
            return 0

        if addr == fwup.CACHE_CLEAN_INV:
            ptr, n, threshold = args[0], args[1], args[2]
            assert threshold == 0, f"threshold must be 0 to avoid 0x4016f418(7), got {threshold}"
            assert (ptr & 63) == 0 and (n & 63) == 0, "cache clean must be 64B aligned"
            self.cleaned_ranges.append((ptr, n, threshold))
            self.last_cleaned_buf = (ptr, n)
            return 0

        if addr == fwup.F_OPEN:
            path = self._cstr(args[0]).upper()
            flags = args[1]
            if flags == 0x101:
                if path in self.files:
                    return 0x7FFF0000
                self.files[path] = bytearray()
                fd = self.next_fd
                self.next_fd += 1
                self.fds[fd] = (path, 0, True)
                return fd
            if path not in self.files:
                return 0x7FFF0000
            fd = self.next_fd
            self.next_fd += 1
            self.fds[fd] = (path, 0, False)
            return fd

        if addr == fwup.F_CLOSE:
            fd = args[0]
            assert fd in self.fds, f"closing unknown fd {fd}"
            del self.fds[fd]
            return 0

        if addr == fwup.F_SEEK:
            fd, off, whence, pos_ptr = args
            path, pos, _ = self.fds[fd]
            sz = len(self.files[path])
            new_pos = off if whence == 0 else (sz + off if whence == 2 else pos + off)
            self.fds[fd] = (path, new_pos, self.fds[fd][2])
            self.debug.write(pos_ptr, struct.pack("<Q", new_pos))
            return 1

        if addr == fwup.F_READ:
            fd, buf_ptr, n, done_ptr = args
            path, pos, writable = self.fds[fd]
            chunk = bytes(self.files[path][pos : pos + n])
            self.debug.write(buf_ptr, chunk)
            self.fds[fd] = (path, pos + len(chunk), writable)
            self.debug.write(done_ptr, struct.pack("<I", len(chunk)))
            return 0

        if addr == fwup.F_WRITE:
            fd, buf_ptr, n, done_ptr, _zero = args
            # Enforce that cache.clean_inv was called for this exact buffer right before F_WRITE!
            assert self.last_cleaned_buf is not None, "DMA hazard: F_WRITE called without prior cache.clean_inv!"
            c_ptr, c_n = self.last_cleaned_buf
            assert c_ptr == buf_ptr and c_n >= n, f"cache clean mismatch: cleaned ({c_ptr:#x},{c_n}) vs write ({buf_ptr:#x},{n})"
            self.last_cleaned_buf = None
            path, pos, writable = self.fds[fd]
            assert writable
            data = self.debug.read(buf_ptr, n)
            fbuf = self.files[path]
            if pos + n > len(fbuf):
                fbuf.extend(bytes(pos + n - len(fbuf)))
            fbuf[pos : pos + n] = data
            self.fds[fd] = (path, pos + n, writable)
            self.debug.write(done_ptr, struct.pack("<I", n))
            return 0

        if addr == fwup.F_REMOVE:
            path = self._cstr(args[0]).upper()
            if path not in self.files:
                return 1
            del self.files[path]
            return 0

        if addr == fwup.F_RENAME:
            src = self._cstr(args[0]).upper()
            dst = self._cstr(args[1]).upper()
            if src not in self.files or dst in self.files:
                return 1
            self.files[dst] = self.files.pop(src)
            if self.corrupt_after_rename and src.endswith("Z8NEW.TMP") and dst.endswith("Z_8_0406.BIN"):
                self.files[dst][0] ^= 0xFF
            return 0

        if addr == fwup.SHA_UPDATE:
            ctx, buf_ptr, n = args
            if ctx not in self.sha_states:
                self.sha_states[ctx] = hashlib.sha256()
            self.sha_states[ctx].update(self.debug.read(buf_ptr, n))
            return 0

        if addr == fwup.SHA_FINAL:
            ctx, out_ptr = args
            digest = self.sha_states.pop(ctx, hashlib.sha256()).digest()
            self.debug.write(out_ptr, digest)
            return 0

        if addr == fwup.UI_CURRENT_PAGE:
            return self.current_page

        if addr == fwup.UI_GOTO_SCREEN:
            assert self.current_page != 0
            return 0

        if addr == fwup.FW_IS_UPDATE_EXIST:
            matches = [k for k in self.files if k.startswith("A:\\Z_8_") and k.endswith(".BIN") and len(k) == 15]
            return 1 if matches else 0

        if addr == fwup.FW_GET_UPDATE_LIST:
            out_ptr = args[0]
            matches = [k for k in self.files if k.startswith("A:\\Z_8_") and k.endswith(".BIN") and len(k) == 15]
            buf = bytearray(256)
            if matches:
                struct.pack_into("<I", buf, 0, 1)
                struct.pack_into("<I", buf, 4, 3)  # dev_id 3 = EG2070 MAIN
                buf[8:18] = b"04.06.p0\x00\x00"
                buf[18:28] = b"03.11\x00\x00\x00\x00\x00"
                struct.pack_into("<I", self.mem[fwup.ADDR_FW_CANCEL_FLAG], 0x11C, 1)
            self.debug.write(out_ptr, bytes(buf))
            return 0

        if addr == fwup.FW_GET_PROPRIETY:
            return self.propriety_code

        if addr == fwup.FW_EXECUTE:
            cb = args[0]
            assert cb == 0, "headless trigger must pass NULL callback (cb=0)"
            assert timeout_ms >= 120000, "Execute requires >=120s timeout for Phase 1 card verify"
            return self.execute_rc

        raise AssertionError(f"unexpected native_call @ {addr:#x}")


class TestZ8UsbFwUpdate(unittest.TestCase):
    def test_real_binary_prologues_stock_and_r10(self):
        base = 0x40160000
        for label, path in (("stock-pool", STOCK_MAIN), ("V71.7-r10", R10_MAIN)):
            if not path.is_file():
                self.skipTest(f"missing {path}")
            blob = path.read_bytes()
            for name, (addr, allowed) in fwup.PROLOGUES.items():
                got = blob[addr - base : addr - base + len(allowed[0])]
                self.assertIn(
                    got,
                    allowed,
                    f"{label}: {name} @ {addr:#x} got {got.hex()} not in {[a.hex() for a in allowed]}",
                )

    def test_hardened_fwpush_cache_clean_atomic_swap_and_preflight(self):
        old_fw = bytearray(b"A" * (16 * 4096))
        new_fw = bytearray(old_fw)
        new_fw[4096 : 4096 + 128] = b"Z" * 128
        new_fw[12 * 4096 : 12 * 4096 + 64] = b"Q" * 64

        cam = MockCamera({r"A:\Z_8_0406.bin": bytes(old_fw)})
        card = fwup.HardenedZ8Card(cam, cam.native_call, max_buf=0x10000)
        card.settle = lambda _s=0: None  # fast unit test
        with tempfile.TemporaryDirectory() as td:
            old_p = Path(td) / "old.bin"
            new_p = Path(td) / "new.bin"
            old_p.write_bytes(bytes(old_fw))
            new_p.write_bytes(bytes(new_fw))
            got_sha = card.hardened_fwpush(new_p, old_p, r"A:\Z_8_0406.bin")

        self.assertEqual(got_sha, hashlib.sha256(bytes(new_fw)).hexdigest())
        self.assertEqual(bytes(cam.files[r"A:\Z_8_0406.BIN"]), bytes(new_fw))
        self.assertNotIn(r"A:\Z8NEW.TMP", cam.files)
        self.assertNotIn(r"A:\Z8OLD.BAK", cam.files)
        self.assertNotIn(r"A:\Z_8_PREV.BIN", cam.files)
        self.assertGreaterEqual(len(cam.cleaned_ranges), 1)
        self.assertEqual(len(cam.fds), 0)

        rep = card.preflight()
        self.assertTrue(rep.go_for_ui)
        self.assertTrue(rep.go_for_headless)
        self.assertEqual(len(rep.targets), 1)
        self.assertEqual(rep.targets[0].dev_id, 3)
        self.assertEqual(rep.targets[0].new_version, "04.06.p0")
        card.release()
        self.assertEqual(len(cam.freed), 1)

    def test_atomic_swap_rollback_on_post_rename_corruption(self):
        old_fw = b"O" * (8 * 4096)
        new_fw = b"N" * (8 * 4096)
        cam = MockCamera({r"A:\Z_8_0406.bin": old_fw})
        cam.corrupt_after_rename = True
        card = fwup.HardenedZ8Card(cam, cam.native_call, max_buf=0x10000)
        card.settle = lambda _s=0: None
        with tempfile.TemporaryDirectory() as td:
            old_p, new_p = Path(td) / "old.bin", Path(td) / "new.bin"
            old_p.write_bytes(old_fw)
            new_p.write_bytes(new_fw)
            with self.assertRaises(RuntimeError):
                card.hardened_fwpush(new_p, old_p, r"A:\Z_8_0406.bin")
        # Original intact target automatically restored from Z8OLD.BAK; no stale backup left!
        self.assertNotIn(r"A:\Z8OLD.BAK", cam.files)
        self.assertEqual(bytes(cam.files[r"A:\Z_8_0406.BIN"]), old_fw)
        card.release()

    def test_hardened_put_wlm(self):
        wlm_data = b"FENESTRA" + bytes(range(256)) * 40
        cam = MockCamera({r"A:\FENESTRA\lut.wlm": b"OLD_WLM"})
        card = fwup.HardenedZ8Card(cam, cam.native_call, max_buf=0x10000)
        card.settle = lambda _s=0: None
        with tempfile.TemporaryDirectory() as td:
            lp = Path(td) / "lut.wlm"
            lp.write_bytes(wlm_data)
            sha = card.hardened_put_file(lp, r"A:\FENESTRA\lut.wlm")
        self.assertEqual(sha, hashlib.sha256(wlm_data).hexdigest())
        self.assertEqual(bytes(cam.files[r"A:\FENESTRA\LUT.WLM"]), wlm_data)
        self.assertNotIn(r"A:\FENESTRA\Z8PUT.BAK", cam.files)
        card.release()

    def test_preflight_blocks_z8_prev_and_low_battery(self):
        cam = MockCamera({r"A:\Z_8_0406.bin": b"X" * 4096, r"A:\Z_8_PREV.bin": b"Y" * 4096})
        cam.propriety_code = 1  # Low battery
        cam.current_page = 0  # LiveView
        card = fwup.HardenedZ8Card(cam, cam.native_call, max_buf=0x10000)
        rep = card.preflight()
        self.assertFalse(rep.go_for_ui)
        self.assertFalse(rep.go_for_headless)
        self.assertTrue(any("Z_8_PREV.bin" in b for b in rep.blockers))
        self.assertTrue(any("LOW_BATTERY" in b for b in rep.blockers))
        with self.assertRaises(SystemExit):
            card.trigger_open_ui()
        with self.assertRaises(SystemExit):
            card.trigger_execute_headless()
        card.release()

    def test_trigger_open_ui_and_execute_headless_order(self):
        cam = MockCamera({r"A:\Z_8_0406.bin": b"X" * 4096})
        card = fwup.HardenedZ8Card(cam, cam.native_call, max_buf=0x10000)

        rep, pg = card.trigger_open_ui(confirm_dialog=True)
        self.assertEqual(pg, fwup.SCREEN_FW_UPDATE_CONFIRM)
        self.assertEqual(cam.calls[-1][0], fwup.UI_GOTO_SCREEN)
        self.assertEqual(cam.calls[-1][1], (0x2E8,))

        # Now test execute-headless: HEAP_FREE must occur BEFORE FW_EXECUTE, with ZERO calls after!
        rep2, rc = card.trigger_execute_headless()
        self.assertEqual(rc, 0)
        self.assertEqual(card.base, 0)  # already released before FW_EXECUTE
        self.assertEqual(cam.calls[-2][0], fwup.HEAP_FREE)
        self.assertEqual(cam.calls[-1][0], fwup.FW_EXECUTE)
        self.assertEqual(cam.calls[-1][1], (0,))
        self.assertEqual(cam.calls[-1][2], 120000)

    def test_fast_fetch_and_wpd_busy_same_frame_retry(self):
        fwup._bootstrap_imports()
        import ptp_client  # type: ignore

        fwup.install_fast_fetch_and_wpd_retry(ptp_client)

        class FakeTransport:
            def __init__(self):
                self.submit_frames = []
                self.fetch_calls = 0

            def write(self, op, params, data):
                self.submit_frames.append(data)
                if len(self.submit_frames) == 1:
                    raise OSError("WPD COM error HRESULT 0x800700aa (The requested resource is in use)")

            def read(self, op, params, max_len):
                self.fetch_calls += 1
                if self.fetch_calls <= 2:
                    raise ptp_client.PtpError(0x2019)
                # Build valid FXP2 reply matching session=1, id=1, op=1, payload=b'OK'
                hdr = bytearray(32 + 2)
                hdr[0:4] = b"FXP2"
                struct.pack_into("<HHQIIII", hdr, 4, 2, 1, 1, 1, 2, 0x80000000, 0)
                hdr[32:34] = b"OK"
                crc = zlib.crc32(bytes(hdr))
                struct.pack_into("<I", hdr, 28, crc)
                return bytes(hdr)

        tr = FakeTransport()
        cli = ptp_client.Client(tr)
        cli.session = 1
        req_id = cli.submit(1, b"hi")
        self.assertEqual(req_id, 1)
        # Same exact frame retried (no duplicate request_id!)
        self.assertEqual(len(tr.submit_frames), 2)
        self.assertEqual(tr.submit_frames[0], tr.submit_frames[1])
        reply = cli.fetch(timeout=2)
        self.assertEqual(reply, b"OK")
        self.assertEqual(tr.fetch_calls, 3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
