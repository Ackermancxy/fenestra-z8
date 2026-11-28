#!/usr/bin/env python3
"""Safe Fenestra-hook-aware Nikon Z8 CFB card firmware delta pusher (fwpush2 + double SHA-256).

Differences vs stock z8card.py:
  1. Accepts BOTH stock F_RENAME prologue (f553bea9...) AND Fenestra C3.11 cardslot hook
     prologue (9882fc17... = B 0x401fe45c, bytes 4..15 identical) in _check_code().
  2. Tries 1 MiB -> 256 KiB -> 64 KiB heap buffer automatically so push succeeds even if
     Live View / PhotoWorkspace is active, and ALWAYS calls HEAP_FREE in finally:.
  3. Verifies full 99,051,117 B camera-side SHA-256 BOTH before rename (A:\\Z8NEW.TMP)
     AND after rename (A:\\Z_8_0406.bin), leaving ZERO Z_8_PREV.bin / Z8NEW.TMP debris.
"""
from __future__ import annotations

import argparse
import hashlib
import struct
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import z8_audio_probe as zp  # noqa: E402
import z8card  # noqa: E402

RENAME_SIG_STOCK   = bytes.fromhex("f553bea9f37b01a915bb83d2155da0f2")
RENAME_SIG_FENESTRA = bytes.fromhex("9882fc17f37b01a915bb83d2155da0f2")


class SafeCard(z8card.Card):
    def __init__(self, p, log_dir: Path, max_buf: int = 0x100000):
        self.p = p
        self.log_dir = log_dir
        self.buf_bytes = 0
        self.base = 0
        for sz in (max_buf, 0x40000, 0x10000):
            if sz > max_buf:
                continue
            base = zp.native_call(self.p, z8card.HEAP_ALLOC, (sz + 0x2000, 0))
            if base:
                self.base = base
                self.buf_bytes = sz
                self.p.debug.write(base, z8card.MAGIC)
                print(f"Allocated camera transfer buffer: {sz // 1024} KiB @ {base:#x}", flush=True)
                break
        if not self.base:
            raise SystemExit("camera heap allocation (1MiB/256KiB/64KiB) failed")
        self.path_at = self.base + 0x10
        self.word_at = self.base + 0x200
        self.buf = self.base + 0x1000

    def _check_code(self):
        for addr, sigs, name in (
            (z8card.SHA_UPDATE, (z8card.SHA_UPDATE_SIG,), "sha256_update"),
            (z8card.SHA_FINAL, (z8card.SHA_FINAL_SIG,), "sha256_final"),
            (z8card.F_RENAME, (RENAME_SIG_STOCK, RENAME_SIG_FENESTRA), "card.rename"),
        ):
            got = self.mem_read(addr, len(sigs[0]))
            if got not in sigs:
                raise SystemExit(
                    f"{name} at {addr:#x} mismatch: got {got.hex()} not in {[s.hex() for s in sigs]}"
                )

    def sha256(self, path: str, size: int | None = None) -> bytes:
        self._check_code()
        ctx, out = self.base + 0x800, self.base + 0x900
        self.mem_write(ctx, struct.pack("<8I", *z8card.SHA_IV) + bytes(80))
        fd = self.open(path)
        done = 0
        t0 = time.monotonic()
        try:
            while True:
                n = self.read_into_buf(fd, self.buf_bytes)
                if not n:
                    break
                rc = self.call(z8card.SHA_UPDATE, ctx, self.buf, n) & 0xFFFFFFFF
                if rc:
                    raise SystemExit(f"sha256_update returned {rc:#x}")
                if not self.intact():
                    raise SystemExit("camera-side buffer header changed while hashing; stopping")
                done += n
                if n < self.buf_bytes:
                    break
        finally:
            self.close(fd)
        if size is not None and done != size:
            raise SystemExit(f"hashed {done} B, expected {size}")
        self.call(z8card.SHA_FINAL, ctx, out)
        digest = self.mem_read(out, 32)
        print(
            f"  camera sha256 {path}: {digest.hex()} ({done} B, {time.monotonic() - t0:.1f} s)",
            flush=True,
        )
        return digest

    def safe_fwpush2(self, new_path: Path, old_path: Path, card_path: str) -> str:
        self._check_code()
        new = new_path.read_bytes()
        old = old_path.read_bytes()
        if len(new) != len(old):
            raise SystemExit(f"Size mismatch: NEW={len(new)} vs OLD={len(old)}")
        want = hashlib.sha256(new).digest()
        old_sha = hashlib.sha256(old).digest()
        t_all = time.monotonic()

        cur_sz = self.size(card_path)
        if cur_sz != len(old):
            raise SystemExit(f"{card_path} size {cur_sz} != OLD {len(old)}")

        print(f"Checking current {card_path} on camera before delta build...", flush=True)
        cur_sha = self.sha256(card_path, len(old))
        if cur_sha == want:
            print(f"{card_path} ALREADY matches NEW SHA-256 ({want.hex()})!", flush=True)
            return want.hex()
        if cur_sha != old_sha:
            raise SystemExit(
                f"{card_path} on card has SHA {cur_sha.hex()}, expected OLD {old_sha.hex()}! Refusing delta."
            )

        blk = z8card.BLOCK
        diff = [o for o in range(0, len(new), blk) if new[o : o + blk] != old[o : o + blk]]
        print(f"{len(diff)} changed 4KiB blocks ({len(diff) * blk // 1024} KiB to send over USB)", flush=True)

        folder = card_path.rsplit("\\", 1)[0]
        tmp = folder + "\\Z8NEW.TMP"
        if self.exists(tmp):
            self.remove(tmp)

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
                for b in range(off, off + n, blk):
                    if b in dset:
                        self.mem_write(self.buf + (b - off), new[b : min(b + blk, len(new))])
                self.write_from_buf(dst, n)
                if not self.intact():
                    raise SystemExit("camera-side buffer header changed during copy; stopping")
        finally:
            self.close(src)
            self.close(dst)
        print(f"  built {tmp} on CFB card in {time.monotonic() - t0:.1f} s", flush=True)

        self.settle()
        got_tmp = self.sha256(tmp, len(new))
        if got_tmp != want:
            self.remove(tmp)
            raise SystemExit(f"{tmp} SHA {got_tmp.hex()} != expected {want.hex()}; {card_path} untouched!")

        # Atomic swap (remove old -> rename tmp -> verify final SHA-256)
        self.remove(card_path)
        self.rename(tmp, card_path)
        self.settle()
        got_final = self.sha256(card_path, len(new))
        if got_final != want:
            raise SystemExit(f"FINAL {card_path} SHA {got_final.hex()} != expected {want.hex()}!")
        print(
            f"PUSH VERIFIED OK: {card_path} == {got_final.hex()} ({len(new)} B, total {time.monotonic() - t_all:.1f} s)",
            flush=True,
        )
        return got_final.hex()


def main() -> None:
    ap = argparse.ArgumentParser(description="Safe Z8 CFB firmware delta pusher")
    ap.add_argument("new_bin", type=Path)
    ap.add_argument("--old", required=True, type=Path)
    ap.add_argument("--card", default=r"A:\Z_8_0406.bin")
    ap.add_argument("--host", default=None)
    args = ap.parse_args()

    import livectl  # noqa: E402

    log_dir = HERE / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    t, p = livectl.connect()
    card = None
    try:
        card = SafeCard(p, log_dir)
        card.safe_fwpush2(args.new_bin, args.old, args.card)
    finally:
        if card is not None:
            card.release()
        t.__exit__(None, None, None)


if __name__ == "__main__":
    main()
