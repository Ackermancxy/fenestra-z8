#!/usr/bin/env python3
"""Read-only V71.7-r15 Live / icon / preview-gate sampler (DRAM/ROM reads only, never writes).

  python r15live.py state --out logs\\X.json         one dump: UI icon state, Live event log, jobs
  python r15live.py watch --secs 120 --out logs\\Y.json   ~8 Hz timeline + event log at the end

Offsets were compiled from work/src-fix37 (sizeof live_runtime 23904, UiState 38432).
"""
import argparse, json, struct, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import livectl  # noqa

ANCHOR = 0xA11640000
BUILD = 0x401FE060
STOCK_ROOTS = None  # resolved via r15probe
PHOTO_MODE_WORD = 0xA03BD062C   # u32, 0 = photo mode (live_ui.c indicator())
EVF_OUT_FLAG = 0xA03229EB0      # u8, nonzero = EVF output
EV = {1: 'press', 2: 'accept', 3: 'short_start', 4: 'ignored', 5: 'soft_cancel', 6: 'release', 7: 'C0',
      8: 'pool', 9: 'geometry', 10: 'alloc', 11: 'freeze', 12: 'freeze_fail', 13: 'mux_begin', 14: 'mux_end',
      15: 'writer', 16: 'ready', 17: 'enc_err', 18: 'mux_abort', 19: 'not_ready', 20: 'icon_fail',
      21: 'mux_stage', 22: 'dcim', 23: 'ui', 24: 'flag', 25: 'mode', 26: 'w5', 27: 'log_save', 28: 'view',
      29: 'pb', 30: 'audio', 31: 'shutter', 32: 'diag1', 33: 'diag2', 34: 'diag3', 40: 'resume', 41: 'warm',
      42: 'mux_pause'}
PHASE = {0: 'OFF', 1: 'REQUESTED', 2: 'READY', 3: 'WARM', 4: 'POST', 5: 'FROZEN', 6: 'ENCODING', 7: 'FAILED'}


def ok(a, n):
    return (0xA00000000 <= a and a + n <= 0xA40000000) or (0x40000000 <= a and a + n <= 0x50000000)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('cmd', choices=['state', 'watch', 'tickets'])
    ap.add_argument('--secs', type=float, default=60)
    ap.add_argument('--out', type=Path, required=True)
    a = ap.parse_args()
    import r15probe
    t, p = livectl.connect()
    try:
        def rm(addr, n):
            if not ok(addr, n):
                raise ValueError(hex(addr))
            return p.debug.read_range(addr, n) if n > 1000 else p.debug.read(addr, n)
        u32 = lambda b, o: struct.unpack_from('<I', b, o)[0]
        u64 = lambda b, o: struct.unpack_from('<Q', b, o)[0]
        bid = u32(rm(BUILD, 4), 0)
        ui, eng, fs = r15probe.resolve_ui_ptrs(rm)
        l0 = u64(rm(ANCHOR, 48), 16)
        cptr = u64(rm(eng + 21768, 8), 0)
        meta = {'build': hex(bid), 'ui': hex(ui), 'eng': hex(eng), 'fs': hex(fs), 'l0': hex(l0), 'cont': hex(cptr)}

        def ui_state():
            b0 = rm(ui, 48)
            d = rm(ui + 12296, 24)          # display.attached .. error
            r = rm(ui + 18096, 64)          # global_overlay, readers, target, gate
            c = rm(ui + 18448, 32)          # last_present_us, presents, refreshes, present_fail, not_current, usb
            ic = rm(ui + 37868, 112)        # icon_phase .. load_retries
            return {
                'shutdown': u32(b0, 24), 'save_error': u32(b0, 28), 'display_status': u32(b0, 40),
                'attached': u32(d, 0), 'nd_error': u32(d, 16),
                'global_overlay': u32(r, 0), 'readers': u32(r, 24), 'target': list(struct.unpack_from('<3I', r, 32)),
                'gate': u64(r, 48),
                'last_present_us': u64(c, 0), 'presents': u32(c, 8), 'refreshes': u32(c, 12),
                'present_fail': u32(c, 16), 'not_current': u32(c, 20),
                'icon_phase': u32(ic, 0), 'icon_retry': u32(ic, 8), 'icon_pose': u32(ic, 12),
                'icon_fallback_until': u64(ic, 28), 'icon_blocked': u32(ic, 36),
                'icon_fail_streak': u32(ic, 52), 'icon_heals': u32(ic, 56), 'target_lost': u32(ic, 84),
                'load_waits': u32(ic, 100), 'load_retries': u32(ic, 104),
            }

        def live_state():
            rt = rm(eng + 1620, 48)        # capture.phase.. (rejected 1648, accepted 1656)
            jobs = rm(cptr, 568)
            m = rm(eng + 12800, 4)
            return {
                'cap_phase': PHASE.get(u32(rt, 0), u32(rt, 0)), 'rejected': u32(rt, 28), 'accepted': u32(rt, 36),
                'ignored': u32(m, 0),
                'audio_warm': u32(rm(eng + 19236, 4), 0), 'crumb_pad': u32(rm(eng + 20076, 4), 0),
                'progress': u32(rm(eng + 21936, 4), 0) & 15, 'review_gate': u32(rm(eng + 23744, 4), 0),
                'mode': u32(jobs, 4), 'tier': u32(jobs, 8), 'press_head': u32(jobs, 12), 'press_tail': u32(jobs, 16),
                'jobs': [(u32(jobs, 96 + i * 88), u32(jobs, 100 + i * 88)) for i in range(4)],
                'mux_active': u32(jobs, 452), 'power_abort': u32(jobs, 460),
                'ring_hr': u32(jobs, 468), 'ring_slots': u32(jobs, 472), 'ring_warm': u32(jobs, 476),
            }

        def events():
            head = u32(rm(eng + 13508, 4), 0)
            raw = rm(eng + 13520, 128 * 24)
            n = min(head, 128)
            rows = []
            for i in range(head - n, head):
                tt, ty, aa, bb = struct.unpack_from('<QIIQ', raw, (i % 128) * 24)
                rows.append({'t': round(tt / 1e6, 4), 'ev': EV.get(ty, ty), 'a': aa, 'b': bb})
            return {'head': head, 'rows': rows}

        def gates():
            return {'photo_mode_word': u32(rm(PHOTO_MODE_WORD, 4), 0), 'evf_out': rm(EVF_OUT_FLAG, 1)[0],
                    'photo0_phase': u32(rm(fs + 576, 4), 0), 'photo1_phase': u32(rm(fs + 4360, 4), 0)}


        def TD():
            return u32(rm(eng + 1948, 4), 0)

        def tickets():
            raw = rm(cptr + 12912, 32 * 88)
            rows = []
            for i in range(32):
                o = i * 88
                desc, gen, size, succ_us = struct.unpack_from('<QQQQ', raw, o)
                fd, fid, epoch, op, sc, cl = struct.unpack_from('<6I', raw, o + 32)
                path = raw[o + 56:o + 88].split(b'\0')[0].decode('latin1')
                if gen or op or path:
                    rows.append({'i': i, 'gen': gen, 'open': op, 'success': sc, 'closed': cl, 'size': size,
                                 'succ_s': round(succ_us / 1e6, 3), 'epoch': epoch, 'path': path, 'desc': hex(desc), 'fd': hex(fd), 'fid': fid})
            rt = rm(eng + 1744, 4)
            return {'ticket_generation': u32(rm(eng + 1940, 4), 0), 'card_epoch': u32(rt, 0), 'ticket_drops': TD(),
                    'floors': [u32(rm(cptr + 96 + i * 88 + 56, 4), 0) for i in range(4)], 'rows': rows}

        if a.cmd == 'tickets':
            out = {'meta': meta, 'tickets': tickets(), 'live': live_state()}
            a.out.write_text(json.dumps(out, indent=1))
            print(json.dumps(out['tickets']))
            return
        if a.cmd == 'state':
            out = {'meta': meta, 'ui': ui_state(), 'live': live_state(), 'gates': gates(), 'events': events()}
            a.out.write_text(json.dumps(out, indent=1))
            print(json.dumps({k: out[k] for k in ('meta', 'ui', 'live', 'gates')}))
            return
        samples = []
        t0 = time.perf_counter()
        while time.perf_counter() - t0 < a.secs:
            ts = round(time.perf_counter() - t0, 3)
            mt = rm(l0 + 8, 296)
            rt = rm(eng + 1620, 4)
            jb = rm(cptr, 480)
            us = rm(ui + 40, 4)
            uc = rm(ui + 18456, 16)
            ph = (u32(rm(fs + 576, 4), 0), u32(rm(fs + 4360, 4), 0))
            vp = u64(rm(0xA032280C8, 8), 0)
            vb = rm(vp + 0x50, 0x88) if ok(vp, 0xd8) else b''
            view = (u32(vb, 4), u32(vb, 0x80)) if vb else (None, None)
            evf = rm(EVF_OUT_FLAG, 1)[0]
            samples.append({
                't': ts, 'grades': u32(mt, 72), 'sub': u32(mt, 280), 'stock': u32(mt, 28), 'aborts': u32(mt, 292),
                'route': u32(mt, 272), 'cap': u32(rt, 0), 'jobs': [u32(jb, 96 + i * 88) for i in range(4)],
                'ptail': u32(jb, 16), 'hr': u32(jb, 468), 'warm': u32(jb, 476),
                'icon_status': u32(us, 0), 'presents': u32(uc, 0), 'pfail': u32(uc, 8), 'notcur': u32(uc, 12),
                'photo': ph, 'view': view, 'evf': evf, 'attached': u32(rm(ui + 12296, 4), 0),
            })
        out = {'meta': meta, 'samples': samples, 'events': events(), 'ui_end': ui_state(), 'live_end': live_state()}
        a.out.write_text(json.dumps(out))
        print('samples', len(samples), 'rate', round(len(samples) / a.secs, 1), 'Hz', 'events', out['events']['head'])
    finally:
        try:
            t.__exit__(None, None, None)
        except Exception:
            pass


if __name__ == '__main__':
    main()
