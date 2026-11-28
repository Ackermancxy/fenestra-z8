#!/usr/bin/env python3
"""Analyze Nikon Z8 Live Photo .MOV files: ffprobe, PTS/DTS cadence, decoded Y frame-diff, and PCM audio silence."""
from __future__ import annotations

import argparse
import json
import math
import statistics
import struct
import subprocess
from pathlib import Path


def run_ffprobe(ffprobe: str, mov: Path) -> dict:
    cmd = [
        ffprobe, "-v", "quiet", "-print_format", "json",
        "-show_format", "-show_streams", "-show_packets",
        str(mov),
    ]
    raw = subprocess.check_output(cmd)
    return json.loads(raw.decode("utf-8", errors="replace"))


def analyze_video_frames(ffmpeg: str, mov: Path, w: int, h: int) -> dict:
    cmd = [
        ffmpeg, "-v", "error", "-i", str(mov),
        "-an", "-f", "rawvideo", "-pix_fmt", "gray", "-",
    ]
    raw = subprocess.check_output(cmd)
    fsize = w * h
    nframes = len(raw) // fsize
    if nframes == 0:
        return {"decoded_frames": 0}
    mads = []
    exact_dups = 0
    near_dups_05 = 0
    near_dups_10 = 0
    max_consec_dup = 0
    cur_consec_dup = 0
    dup_indices = []
    # Subsample stride 16 for speed while preserving exact-dup check on full frame
    prev = memoryview(raw[0:fsize])
    for i in range(1, nframes):
        cur = memoryview(raw[i * fsize : (i + 1) * fsize])
        if cur == prev:
            mad = 0.0
            exact_dups += 1
            cur_consec_dup += 1
            dup_indices.append(i)
        else:
            cur_consec_dup = 0
            # Fast strided MAD across 1/16 pixels (every 4th row, every 4th col)
            s = 0
            cnt = 0
            for y in range(0, h, 4):
                row_off = y * w
                p_row = prev[row_off : row_off + w : 4]
                c_row = cur[row_off : row_off + w : 4]
                for a, b in zip(p_row, c_row):
                    s += a - b if a >= b else b - a
                cnt += len(p_row)
            mad = s / max(1, cnt)
        if cur_consec_dup > max_consec_dup:
            max_consec_dup = cur_consec_dup
        if mad < 0.05:
            near_dups_05 += 1
        if mad < 1.0:
            near_dups_10 += 1
        mads.append(mad)
        prev = cur

    mean_luma_first = sum(raw[0:fsize:16]) / (fsize // 16)
    mean_luma_mid = sum(raw[(nframes // 2) * fsize : (nframes // 2 + 1) * fsize : 16]) / (fsize // 16)
    mean_luma_last = sum(raw[(nframes - 1) * fsize : nframes * fsize : 16]) / (fsize // 16)

    # Top 5 largest MAD transitions (spot jumps/shutter cut)
    top_jumps = sorted(
        [(round(m, 3), idx + 1) for idx, m in enumerate(mads)],
        reverse=True,
    )[:5]

    return {
        "decoded_frames": nframes,
        "exact_byte_dups": exact_dups,
        "near_dups_mad_lt_0_05": near_dups_05,
        "near_dups_mad_lt_1_0": near_dups_10,
        "max_consec_exact_dup": max_consec_dup,
        "dup_frame_indices_first20": dup_indices[:20],
        "mad_min": round(min(mads), 4) if mads else 0.0,
        "mad_median": round(statistics.median(mads), 4) if mads else 0.0,
        "mad_mean": round(statistics.mean(mads), 4) if mads else 0.0,
        "mad_max": round(max(mads), 4) if mads else 0.0,
        "top5_mad_jumps": [{"frame": f, "mad": m} for m, f in top_jumps],
        "mean_luma_first_mid_last": [round(mean_luma_first, 2), round(mean_luma_mid, 2), round(mean_luma_last, 2)],
    }


def analyze_audio_pcm(ffmpeg: str, mov: Path, sr: int, ch: int) -> dict:
    cmd = [
        ffmpeg, "-v", "error", "-i", str(mov),
        "-vn", "-f", "s16le", "-acodec", "pcm_s16le", "-",
    ]
    raw = subprocess.check_output(cmd)
    n_samples_total = len(raw) // 2
    n_frames = n_samples_total // max(1, ch)
    if n_frames == 0:
        return {"decoded_frames": 0}
    samples = struct.unpack(f"<{n_samples_total}h", raw)

    # Peak & RMS overall
    peak = max(abs(x) for x in samples)
    sq_sum = sum(x * x for x in samples)
    rms = math.sqrt(sq_sum / n_samples_total)
    rms_db = 20.0 * math.log10(rms / 32768.0) if rms > 0 else -120.0
    peak_db = 20.0 * math.log10(peak / 32768.0) if peak > 0 else -120.0

    # Exact-zero leading & trailing audio frames (all channels == 0)
    lead_zero_frames = 0
    for i in range(n_frames):
        off = i * ch
        if all(samples[off + c] == 0 for c in range(ch)):
            lead_zero_frames += 1
        else:
            break

    trail_zero_frames = 0
    for i in range(n_frames - 1, -1, -1):
        off = i * ch
        if all(samples[off + c] == 0 for c in range(ch)):
            trail_zero_frames += 1
        else:
            break

    # Quiet threshold (abs <= 8, i.e., < -72 dBFS) leading & trailing
    lead_quiet_frames = 0
    for i in range(n_frames):
        off = i * ch
        if all(abs(samples[off + c]) <= 8 for c in range(ch)):
            lead_quiet_frames += 1
        else:
            break

    trail_quiet_frames = 0
    for i in range(n_frames - 1, -1, -1):
        off = i * ch
        if all(abs(samples[off + c]) <= 8 for c in range(ch)):
            trail_quiet_frames += 1
        else:
            break

    # 10ms window RMS (-65 dBFS silence detection & mid-clip exact-zero runs)
    win = max(1, sr // 100)  # 10 ms
    win_dbs = []
    lead_10ms_silent_ms = 0
    leading = True
    for start in range(0, n_frames, win):
        end = min(n_frames, start + win)
        seg = samples[start * ch : end * ch]
        wrms = math.sqrt(sum(x * x for x in seg) / max(1, len(seg)))
        wdb = 20.0 * math.log10(wrms / 32768.0) if wrms > 0 else -120.0
        win_dbs.append(round(wdb, 1))
        if leading and wdb < -65.0:
            lead_10ms_silent_ms += int(round((end - start) * 1000.0 / sr))
        else:
            leading = False

    # 100ms RMS timeline
    win100 = max(1, sr // 10)
    timeline_100ms_db = []
    for start in range(0, n_frames, win100):
        end = min(n_frames, start + win100)
        seg = samples[start * ch : end * ch]
        wrms = math.sqrt(sum(x * x for x in seg) / max(1, len(seg)))
        wdb = 20.0 * math.log10(wrms / 32768.0) if wrms > 0 else -120.0
        timeline_100ms_db.append(round(wdb, 1))

    # Any exact-zero runs >= 5 ms anywhere in the clip
    zero_runs = []
    run_start = None
    for i in range(n_frames):
        off = i * ch
        is_z = all(samples[off + c] == 0 for c in range(ch))
        if is_z and run_start is None:
            run_start = i
        elif not is_z and run_start is not None:
            dur_ms = (i - run_start) * 1000.0 / sr
            if dur_ms >= 5.0:
                zero_runs.append({
                    "start_ms": round(run_start * 1000.0 / sr, 1),
                    "end_ms": round(i * 1000.0 / sr, 1),
                    "dur_ms": round(dur_ms, 1),
                })
            run_start = None
    if run_start is not None:
        dur_ms = (n_frames - run_start) * 1000.0 / sr
        if dur_ms >= 5.0:
            zero_runs.append({
                "start_ms": round(run_start * 1000.0 / sr, 1),
                "end_ms": round(n_frames * 1000.0 / sr, 1),
                "dur_ms": round(dur_ms, 1),
            })

    return {
        "decoded_frames": n_frames,
        "duration_s": round(n_frames / sr, 4),
        "sample_rate": sr,
        "channels": ch,
        "peak_int16": peak,
        "peak_dbfs": round(peak_db, 2),
        "rms_dbfs": round(rms_db, 2),
        "lead_exact_zero_ms": round(lead_zero_frames * 1000.0 / sr, 2),
        "trail_exact_zero_ms": round(trail_zero_frames * 1000.0 / sr, 2),
        "lead_quiet_le8_ms": round(lead_quiet_frames * 1000.0 / sr, 2),
        "trail_quiet_le8_ms": round(trail_quiet_frames * 1000.0 / sr, 2),
        "lead_10ms_lt_neg65db_ms": lead_10ms_silent_ms,
        "zero_runs_ge_5ms": zero_runs,
        "timeline_100ms_dbfs": timeline_100ms_db,
    }


def analyze_one(ffprobe: str, ffmpeg: str, mov: Path) -> dict:
    probe = run_ffprobe(ffprobe, mov)
    fmt = probe.get("format") or {}
    streams = probe.get("streams") or []
    pkts = probe.get("packets") or []

    vstream = next((s for s in streams if s.get("codec_type") == "video"), None)
    astream = next((s for s in streams if s.get("codec_type") == "audio"), None)

    v_pkts = [p for p in pkts if p.get("codec_type") == "video"]
    a_pkts = [p for p in pkts if p.get("codec_type") == "audio"]

    v_pts = sorted(float(p["pts_time"]) for p in v_pkts if "pts_time" in p)
    v_deltas_ms = [round((b - a) * 1000.0, 3) for a, b in zip(v_pts, v_pts[1:])]
    v_durs_ms = [round(float(p["duration_time"]) * 1000.0, 3) for p in v_pkts if "duration_time" in p]
    v_sizes = [int(p["size"]) for p in v_pkts if "size" in p]

    out = {
        "file": mov.name,
        "bytes": mov.stat().st_size,
        "format_duration_s": float(fmt.get("duration", 0)),
        "bit_rate": int(fmt.get("bit_rate", 0)) if fmt.get("bit_rate") else None,
        "video": None,
        "audio": None,
    }
    if vstream:
        w = int(vstream["width"])
        h = int(vstream["height"])
        out["video"] = {
            "codec": vstream.get("codec_name"),
            "profile": vstream.get("profile"),
            "pix_fmt": vstream.get("pix_fmt"),
            "width": w,
            "height": h,
            "duration_s": float(vstream.get("duration", 0)),
            "start_time_s": float(vstream.get("start_time", 0)),
            "nb_frames": int(vstream.get("nb_frames", len(v_pkts))),
            "avg_frame_rate": vstream.get("avg_frame_rate"),
            "r_frame_rate": vstream.get("r_frame_rate"),
            "pkt_count": len(v_pkts),
            "pts_delta_ms_min": min(v_deltas_ms) if v_deltas_ms else None,
            "pts_delta_ms_median": round(statistics.median(v_deltas_ms), 3) if v_deltas_ms else None,
            "pts_delta_ms_max": max(v_deltas_ms) if v_deltas_ms else None,
            "pts_deltas_gt_40ms": sum(1 for d in v_deltas_ms if d > 40.0),
            "pkt_dur_ms_unique": sorted(set(v_durs_ms))[:10],
            "pkt_size_min_med_max": [min(v_sizes), int(statistics.median(v_sizes)), max(v_sizes)] if v_sizes else None,
            "frame_diff": analyze_video_frames(ffmpeg, mov, w, h),
        }
    if astream:
        sr = int(astream.get("sample_rate", 48000))
        ch = int(astream.get("channels", 2))
        out["audio"] = {
            "codec": astream.get("codec_name"),
            "sample_rate": sr,
            "channels": ch,
            "duration_s": float(astream.get("duration", 0)),
            "start_time_s": float(astream.get("start_time", 0)),
            "pkt_count": len(a_pkts),
            "pcm": analyze_audio_pcm(ffmpeg, mov, sr, ch),
        }
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ffprobe", default="ffprobe")
    ap.add_argument("--ffmpeg", default="ffmpeg")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("files", nargs="+", type=Path)
    args = ap.parse_args()

    res = [analyze_one(args.ffprobe, args.ffmpeg, p) for p in args.files]
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(res, indent=2) + "\n", encoding="utf-8")
    for r in res:
        v = r["video"] or {}
        fd = v.get("frame_diff") or {}
        a = r["audio"] or {}
        pcm = a.get("pcm") or {}
        print(
            f"{r['file']}: {r['bytes']} B dur={r['format_duration_s']:.3f}s | "
            f"V={v.get('codec')} {v.get('width')}x{v.get('height')} {fd.get('decoded_frames')}f "
            f"fps={v.get('avg_frame_rate')} dPTS=[{v.get('pts_delta_ms_min')},{v.get('pts_delta_ms_median')},{v.get('pts_delta_ms_max')}]ms "
            f"exactDup={fd.get('exact_byte_dups')} nearDup<0.05={fd.get('near_dups_mad_lt_0_05')} "
            f"mad=[{fd.get('mad_min')},{fd.get('mad_median')},{fd.get('mad_max')}] | "
            f"A={a.get('codec')} {a.get('sample_rate')}Hz {a.get('channels')}ch dur={pcm.get('duration_s')}s "
            f"rms={pcm.get('rms_dbfs')}dB peak={pcm.get('peak_dbfs')}dB "
            f"leadZero={pcm.get('lead_exact_zero_ms')}ms leadQuiet={pcm.get('lead_quiet_le8_ms')}ms "
            f"lead<-65dB={pcm.get('lead_10ms_lt_neg65db_ms')}ms trailZero={pcm.get('trail_exact_zero_ms')}ms "
            f"zeroRuns={pcm.get('zero_runs_ge_5ms')}",
            flush=True,
        )


if __name__ == "__main__":
    main()
