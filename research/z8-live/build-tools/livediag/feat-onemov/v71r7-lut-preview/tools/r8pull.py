#!/usr/bin/env python3
"""Safe Nikon Z8 card scanner & file puller for V71.7-r8 audit.

Supports:
  - Fast targeted WPD/MTP scan & pull (skips old DCIM folders, releases COM + gc.collect() per file).
  - Small 64 KiB HEAP_ALLOC (0x12000 B, always freed in finally:) F_OPEN/F_READ/F_CLOSE pull
    for paths not exposed over stock MTP (e.g., A:\\LIVE\\108NCZ_8, A:\\FENESTRA, B:\\...).
  - Explicit per-file progress printouts & hard per-file timeout so nothing can hang.
"""
from __future__ import annotations

import argparse
import ctypes as c
import gc
import struct
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import livectl  # noqa: E402
import z8_audio_probe as zp  # noqa: E402

OBJ_GUID = "{EF6B490D-5CD8-437A-AFFC-DA8B60EE4A3C}"
RES_GUID = "{E81E79BE-34F0-41BF-B53F-F1A06AE87842}"

F_OPEN, F_READ, F_CLOSE, F_SEEK = 0x402DD4F8, 0x402DD6C8, 0x402DD558, 0x402DD8E8
D_OPEN, D_READ, D_CLOSE = 0x402DDC6C, 0x402DDD1C, 0x402DDD6C
HEAP_ALLOC, HEAP_FREE = 0x40D2C408, 0x40D2C448

BUF_BYTES = 0x10000  # Small 64 KiB heap buffer (never 1 MiB while LV/LUT/Live active)
ALLOC_BYTES = BUF_BYTES + 0x2000
CHUNK = 1008


def s32(v: int) -> int:
    v &= 0xFFFFFFFF
    return v - (1 << 32) if (v & 0x80000000) else v


def _mtp_children(content, oid: str) -> list[str]:
    enum = content.EnumObjects(0, oid, None)
    ids: list[str] = []
    try:
        while True:
            r = enum.Next(1)
            if not r or r[1] == 0 or not r[0]:
                break
            ids.append(r[0])
    finally:
        del enum
        gc.collect()
    return ids


def _mtp_info(props, keys, K, oid: str) -> dict:
    v = props.GetValues(oid, keys)
    out: dict = {"id": oid}
    try:
        for n, k in K.items():
            try:
                if n == "size":
                    out[n] = v.GetUnsignedLargeIntegerValue(c.byref(k))
                elif n == "ctype":
                    out[n] = str(v.GetGuidValue(c.byref(k)))
                else:
                    out[n] = v.GetStringValue(c.byref(k))
            except Exception:
                pass
    finally:
        del v
    return out


def mtp_scan_targets(target_folders: tuple[str, ...] = ("108NCZ_8", "LIVE", "FENESTRA")) -> dict:
    """Fast targeted WPD/MTP scan: only descends into DCIM/<108NCZ_8>, LIVE, FENESTRA."""
    log = zp.Log(HERE / "logs", "r8mtp")
    t = zp.open_transport(zp.find_host(None), log)
    t.__enter__()
    result = {"storages": [], "matches": {}}
    try:
        content = t.device.Content()
        props = content.Properties()
        keys = t.client.CreateObject(
            t.types.PortableDeviceKeyCollection, interface=t.api.IPortableDeviceKeyCollection
        )
        # pid 4=NAME, 12=ORIGINAL_FILE_NAME, 11=SIZE, 7=CONTENT_TYPE, 19=DATE_MODIFIED, 18=DATE_CREATED
        K = {
            n: t.key(pid, OBJ_GUID)
            for n, pid in (
                ("name", 4), ("file", 12), ("size", 11),
                ("ctype", 7), ("date_mod", 19), ("date_cre", 18),
            )
        }
        for k in K.values():
            keys.Add(c.byref(k))

        for sto in _mtp_children(content, "DEVICE"):
            si = _mtp_info(props, keys, K, sto)
            sname = si.get("file") or si.get("name") or sto
            top_items = []
            for ch in _mtp_children(content, sto):
                ci = _mtp_info(props, keys, K, ch)
                cname = (ci.get("file") or ci.get("name") or ch)
                top_items.append({"id": ch, "name": cname, "size": ci.get("size")})
                cu = cname.upper()
                if cu == "DCIM":
                    for sub in _mtp_children(content, ch):
                        sbi = _mtp_info(props, keys, K, sub)
                        sbname = sbi.get("file") or sbi.get("name") or sub
                        if sbname.upper() in target_folders:
                            files = []
                            for fobj in _mtp_children(content, sub):
                                fi = _mtp_info(props, keys, K, fobj)
                                fname = fi.get("file") or fi.get("name") or fobj
                                files.append({
                                    "id": fobj, "name": fname,
                                    "size": fi.get("size", 0),
                                    "date": fi.get("date_mod") or fi.get("date_cre") or "",
                                })
                            result["matches"][f"{sto}/DCIM/{sbname}"] = files
                elif cu in target_folders:
                    # Descend up to 2 levels for LIVE / FENESTRA
                    sublist = []
                    for sub in _mtp_children(content, ch):
                        sbi = _mtp_info(props, keys, K, sub)
                        sbname = sbi.get("file") or sbi.get("name") or sub
                        if sbi.get("ctype", "").upper().startswith("{27E2E392") or not sbi.get("size"):
                            kids = []
                            for fobj in _mtp_children(content, sub):
                                fi = _mtp_info(props, keys, K, fobj)
                                fname = fi.get("file") or fi.get("name") or fobj
                                kids.append({
                                    "id": fobj, "name": fname,
                                    "size": fi.get("size", 0),
                                    "date": fi.get("date_mod") or fi.get("date_cre") or "",
                                })
                            result["matches"][f"{sto}/{cname}/{sbname}"] = kids
                        else:
                            sublist.append({
                                "id": sub, "name": sbname,
                                "size": sbi.get("size", 0),
                                "date": sbi.get("date_mod") or sbi.get("date_cre") or "",
                            })
                    if sublist:
                        result["matches"][f"{sto}/{cname}"] = sublist
            result["storages"].append({"id": sto, "name": sname, "top": top_items})
        del keys, props, content
        gc.collect()
    finally:
        t.__exit__(None, None, None)
        gc.collect()
    return result


def mtp_pull_ids(items: list[tuple[str, str]], out_dir: Path, timeout_s: float = 45.0) -> list[dict]:
    """Pull specific (object_id, filename) pairs via WPD/MTP, releasing COM stream + gc after EVERY file."""
    out_dir.mkdir(parents=True, exist_ok=True)
    log = zp.Log(HERE / "logs", "r8mtppull")
    t = zp.open_transport(zp.find_host(None), log)
    t.__enter__()
    pulled = []
    try:
        content = t.device.Content()
        res = content.Transfer()
        rk = t.key(0, RES_GUID)
        for oid, fname in items:
            dst = out_dir / fname
            t0 = time.monotonic()
            n = 0
            stream = None
            try:
                r = res.GetStream(oid, c.byref(rk), 0, 0)
                seq = r if isinstance(r, (tuple, list)) else [r]
                stream = next(x for x in seq if hasattr(x, "RemoteRead") or hasattr(x, "Read"))
                with dst.open("wb") as f:
                    while True:
                        if time.monotonic() - t0 > timeout_s:
                            raise TimeoutError(f"MTP timeout >{timeout_s}s on {fname} at {n} B")
                        data, got = stream.RemoteRead(262144)
                        if not got:
                            break
                        f.write(bytes(data[:got]))
                        n += got
                dt = max(1e-3, time.monotonic() - t0)
                print(f"MTP OK {fname}: {n} B in {dt:.2f}s ({n/dt/1e6:.2f} MB/s)", flush=True)
                pulled.append({"name": fname, "bytes": n, "seconds": round(dt, 2), "method": "mtp"})
            finally:
                if stream is not None:
                    try:
                        del stream
                    except Exception:
                        pass
                gc.collect()
        del res, content
        gc.collect()
    finally:
        t.__exit__(None, None, None)
        gc.collect()
    return pulled


class Card64K:
    """Safe small-buffer (64 KiB) card reader using stock Z8 F_OPEN/F_READ/F_SEEK/F_CLOSE/D_*."""

    def __init__(self, p):
        self.p = p
        self.base = zp.native_call(p, HEAP_ALLOC, (ALLOC_BYTES, 0), timeout_ms=10000)
        if not self.base:
            raise RuntimeError(f"HEAP_ALLOC({ALLOC_BYTES:#x}) failed")
        self.path_at = self.base + 0x10
        self.word_at = self.base + 0x200
        self.entry_at = self.base + 0x400
        self.buf = self.base + 0x1000

    def release(self):
        if self.base:
            try:
                zp.native_call(self.p, HEAP_FREE, (self.base,), timeout_ms=10000)
            finally:
                self.base = 0

    def _call(self, addr: int, *args, timeout_ms: int = 10000) -> int:
        return zp.native_call(self.p, addr, args, timeout_ms)

    def _put_path(self, path: str) -> int:
        raw = path.encode("ascii") + b"\x00"
        if len(raw) > 0x1E0:
            raise ValueError("path too long")
        self.p.debug.write(self.path_at, raw)
        return self.path_at

    def ls(self, dir_path: str, max_entries: int = 200) -> list[str]:
        self._put_path(dir_path)
        self.p.debug.write(self.word_at, b"\xff" * 4)
        rc = s32(self._call(D_OPEN, self.path_at, self.word_at))
        fd = s32(self.p.u32(self.word_at))
        if rc or fd < 0:
            return []
        out: list[str] = []
        try:
            for _ in range(max_entries):
                self.p.debug.write(self.entry_at, bytes(0x200))
                rc = s32(self._call(D_READ, fd & 0xFFFFFFFF, self.entry_at))
                if rc:
                    break
                raw = bytes(self.p.debug.read(self.entry_at, 0x200))
                names = zp.entry_names(raw)
                if names:
                    out.append(names[-1])
        finally:
            self._call(D_CLOSE, fd & 0xFFFFFFFF)
        return out

    def stat_size(self, path: str) -> int | None:
        fd = s32(self._call(F_OPEN, self._put_path(path), 0, 0x20))
        if fd < 0 or (fd & 0xFFFFFFFF) == 0x7FFF0000:
            return None
        fd_u = fd & 0xFFFFFFFF
        try:
            self.p.debug.write(self.word_at, bytes(8))
            ok = self._call(F_SEEK, fd_u, 0, 2, self.word_at) & 0xFFFFFFFF
            if not ok:
                return None
            return struct.unpack("<Q", self.p.debug.read(self.word_at, 8))[0]
        finally:
            self._call(F_CLOSE, fd_u)

    def get(
        self,
        card_path: str,
        dst: Path,
        timeout_s: float = 300.0,
        stall_timeout_s: float = 25.0,
        chunk_size: int = BUF_BYTES,
    ) -> dict:
        fd = s32(self._call(F_OPEN, self._put_path(card_path), 0, 0x20))
        if fd < 0 or (fd & 0xFFFFFFFF) == 0x7FFF0000:
            raise FileNotFoundError(f"open failed: {card_path} ({fd & 0xFFFFFFFF:#x})")
        fd_u = fd & 0xFFFFFFFF
        total = 0
        t0 = time.monotonic()
        last_log = t0
        last_prog = t0
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp_dst = dst.with_suffix(dst.suffix + ".part")
        try:
            # Query total size first for clear progress
            self.p.debug.write(self.word_at, bytes(8))
            sz = 0
            if self._call(F_SEEK, fd_u, 0, 2, self.word_at) & 0xFFFFFFFF:
                sz = struct.unpack("<Q", self.p.debug.read(self.word_at, 8))[0]
                self._call(F_SEEK, fd_u, 0, 0, self.word_at)
            with tmp_dst.open("wb") as f:
                while True:
                    now = time.monotonic()
                    if now - t0 > timeout_s:
                        raise TimeoutError(f"Card64K timeout >{timeout_s}s on {card_path} at {total}/{sz} B")
                    if now - last_prog > stall_timeout_s:
                        raise TimeoutError(f"Card64K stall >{stall_timeout_s}s on {card_path} at {total}/{sz} B")
                    self.p.debug.write(self.word_at, bytes(4))
                    rc = self._call(F_READ, fd_u, self.buf, chunk_size, self.word_at) & 0xFFFFFFFF
                    done = self.p.u32(self.word_at)
                    if rc or done > chunk_size:
                        raise IOError(f"F_READ failed on {card_path}: rc={rc:#x} done={done}")
                    if done == 0:
                        break
                    data = bytearray()
                    while len(data) < done:
                        now = time.monotonic()
                        if now - t0 > timeout_s:
                            raise TimeoutError(f"Card64K read timeout >{timeout_s}s on {card_path} at {total + len(data)}/{sz} B")
                        if now - last_prog > stall_timeout_s:
                            raise TimeoutError(f"Card64K read stall >{stall_timeout_s}s on {card_path} at {total + len(data)}/{sz} B")
                        part = self.p.debug.read(self.buf + len(data), min(CHUNK, done - len(data)))
                        if part:
                            data += part
                            last_prog = time.monotonic()
                    f.write(data)
                    total += done
                    now = time.monotonic()
                    if now - last_log >= 5.0 or done < chunk_size or (sz and total >= sz):
                        rate = total / max(1e-3, now - t0) / 1024.0
                        pct = (100.0 * total / sz) if sz else 100.0
                        print(f"  {card_path}: {total}/{sz} B ({pct:.1f}%, {rate:.1f} KiB/s, {now - t0:.1f}s)", flush=True)
                        last_log = now
            if sz and total != sz:
                raise IOError(f"Size mismatch on {card_path}: got {total} != expected {sz}")
            tmp_dst.replace(dst)
        finally:
            self._call(F_CLOSE, fd_u)
            if tmp_dst.exists():
                try:
                    tmp_dst.unlink()
                except Exception:
                    pass
        dt = max(1e-3, time.monotonic() - t0)
        print(f"CARD64K OK {card_path}: {total} B in {dt:.2f}s ({total/dt/1024:.1f} KiB/s) -> {dst}", flush=True)
        return {"path": card_path, "name": dst.name, "bytes": total, "seconds": round(dt, 2), "method": "card64k"}


def main() -> None:
    ap = argparse.ArgumentParser(description="Safe Z8 card scanner & puller (WPD/MTP + 64 KiB HEAP_ALLOC)")
    ap.add_argument("mode", choices=["scan", "pull-mtp", "pull-card"])
    ap.add_argument("--out", type=Path, default=HERE / "pulled_r8_audit")
    ap.add_argument("--timeout", type=float, default=300.0)
    ap.add_argument("--stall-timeout", type=float, default=25.0)
    ap.add_argument("--items", nargs="*", default=[], help="For pull-mtp: oid=name; for pull-card: A:\\path")
    args = ap.parse_args()

    if args.mode == "scan":
        print("=== 1. WPD/MTP TARGETED SCAN ===", flush=True)
        m = mtp_scan_targets()
        for s in m["storages"]:
            print(f"STORAGE {s['id']} ({s['name']}): {[x['name'] for x in s['top']]}", flush=True)
        for path, files in m["matches"].items():
            print(f"\nMTP {path} ({len(files)} items):", flush=True)
            for f in files[-20:]:
                print(f"  {f['name']:24s} {f['size']:12d} B  date={f['date']}  id={f['id']}", flush=True)

        print("\n=== 2. CARD64K SCAN (A/B LIVE & FENESTRA) ===", flush=True)
        t, p = livectl.connect()
        c64 = None
        try:
            c64 = Card64K(p)
            print(f"Allocated 64KiB scratch at {c64.base:#x}", flush=True)
            for d in ("A:\\LIVE", "A:\\LIVE\\108NCZ_8", "B:\\LIVE", "B:\\LIVE\\108NCZ_8", "A:\\FENESTRA", "B:\\FENESTRA"):
                ents = c64.ls(d)
                print(f"\nDIR {d} ({len(ents)} entries):", flush=True)
                show = ents[-25:] if "108NCZ_8" in d else ents
                for name in show:
                    if name in (".", ".."):
                        continue
                    fp = f"{d}\\{name}"
                    sz = c64.stat_size(fp) if ("." in name) else None
                    print(f"  {name:24s} size={sz}", flush=True)
            # Quick 32 KiB debug read throughput check
            t0 = time.monotonic()
            for off in range(0, 32 * CHUNK, CHUNK):
                p.debug.read(c64.buf + off, CHUNK)
            dt = max(1e-3, time.monotonic() - t0)
            print(f"\nDebug read throughput: {32 * CHUNK / dt / 1024:.1f} KiB/s ({dt:.2f}s for 32 KiB)", flush=True)
        finally:
            if c64 is not None:
                c64.release()
            t.__exit__(None, None, None)

    elif args.mode == "pull-mtp":
        pairs = []
        for it in args.items:
            oid, name = it.split("=", 1)
            pairs.append((oid, name))
        mtp_pull_ids(pairs, args.out, timeout_s=args.timeout)

    elif args.mode == "pull-card":
        t, p = livectl.connect()
        c64 = None
        try:
            c64 = Card64K(p)
            print(f"Allocated 64KiB scratch at {c64.base:#x}", flush=True)
            for cp in args.items:
                fname = cp.rsplit("\\", 1)[-1]
                try:
                    c64.get(cp, args.out / fname, timeout_s=args.timeout, stall_timeout_s=args.stall_timeout)
                except Exception as e:
                    print(f"ERROR {cp}: {e}", flush=True)
        finally:
            if c64 is not None:
                c64.release()
            t.__exit__(None, None, None)


if __name__ == "__main__":
    main()
