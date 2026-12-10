#!/usr/bin/env python3
"""Measure loudness statistics and the voice-to-quiet RMS gap for media files.

Reports overall RMS, sample peak, crest factor, frame RMS percentiles (p10, p20, p50,
p90), and voice-to-quiet gap (p90 - p20 dB). By default also runs ffmpeg's first-pass
loudnorm measurement to report integrated LUFS, true peak (dBTP), LRA, and the linear
gain offset needed to hit --target (default -14 LUFS).

Pass both raw and processed cuts covering the same segment bounds to confirm audio
processing did not pull up room echo (a shrinking gap means tails got louder relative
to speech).
"""

from __future__ import annotations

import argparse
import array
import json
import math
import re
import subprocess
import sys

LOUDNORM_JSON_RE = re.compile(r"\{[^{}]*\"input_i\"[^{}]*\}", re.DOTALL)
FULL_SCALE = 32768.0


def _input_window_args(start: float, duration: float) -> list[str]:
    args: list[str] = []
    if start > 0:
        args += ["-ss", f"{start:.6f}"]
    if duration > 0:
        args += ["-t", f"{duration:.6f}"]
    return args


def extract_pcm_s16(path: str, stream: str, sample_rate: int, start: float, duration: float) -> array.array:
    cmd = [
        "ffmpeg",
        "-v",
        "error",
        "-i",
        path,
        "-vn",
        *_input_window_args(start, duration),
        "-map",
        f"0:{stream}",
        "-ac",
        "1",
        "-ar",
        str(sample_rate),
        "-f",
        "s16le",
        "-",
    ]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        raise SystemExit(f"ffmpeg failed reading {path}: {err or proc.returncode}")
    usable = len(proc.stdout) - (len(proc.stdout) % 2)
    samples = array.array("h")
    samples.frombytes(proc.stdout[:usable])
    if sys.byteorder != "little":
        samples.byteswap()
    if not samples:
        raise SystemExit(f"No audio samples extracted from {path}.")
    return samples


def measure_loudnorm(path: str, stream: str, target_lufs: float, start: float, duration: float) -> dict[str, float]:
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-nostats",
        "-v",
        "info",
        "-i",
        path,
        "-vn",
        *_input_window_args(start, duration),
        "-map",
        f"0:{stream}",
        "-af",
        f"loudnorm=I={target_lufs:.1f}:TP=-1.0:LRA=11.0:print_format=json",
        "-f",
        "null",
        "-",
    ]
    proc = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=False)
    stderr = proc.stderr.decode("utf-8", errors="replace")
    if proc.returncode != 0:
        raise SystemExit(f"ffmpeg loudnorm failed on {path}: {stderr.strip().splitlines()[-1] if stderr.strip() else proc.returncode}")
    matches = LOUDNORM_JSON_RE.findall(stderr)
    if not matches:
        raise SystemExit(f"Could not locate loudnorm JSON block in ffmpeg output for {path}.")
    payload = json.loads(matches[-1])
    return {
        "input_i": float(payload["input_i"]),
        "input_tp": float(payload["input_tp"]),
        "input_lra": float(payload["input_lra"]),
    }


def percentile(sorted_vals: list[float], pct: float) -> float:
    idx = (len(sorted_vals) - 1) * (pct / 100.0)
    lo = int(idx)
    hi = min(lo + 1, len(sorted_vals) - 1)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (idx - lo)


def compute_rms_stats(samples: array.array, sample_rate: int, frame_ms: float, floor_db: float) -> dict[str, float]:
    step = max(1, round(sample_rate * frame_ms / 1000.0))
    n_frames = len(samples) // step
    if n_frames == 0:
        raise SystemExit("Audio excerpt is shorter than one analysis frame.")

    inv_fs_sq = 1.0 / (FULL_SCALE * FULL_SCALE)
    total_sq = 0.0
    peak_abs = 0
    frame_dbs: list[float] = []
    for i in range(n_frames):
        off = i * step
        chunk = samples[off : off + step]
        sq = 0
        for s in chunk:
            sq += s * s
            a = -s if s < 0 else s
            if a > peak_abs:
                peak_abs = a
        total_sq += sq
        db = 10.0 * math.log10((sq / step) * inv_fs_sq + 1e-12)
        if db > floor_db:
            frame_dbs.append(db)

    if not frame_dbs:
        raise SystemExit(f"All {n_frames} frames fall at or below --floor {floor_db:.1f} dBFS.")

    frame_dbs.sort()
    overall_rms = 10.0 * math.log10((total_sq / (n_frames * step)) * inv_fs_sq + 1e-12)
    peak_db = 20.0 * math.log10(peak_abs / FULL_SCALE + 1e-12)
    p10 = percentile(frame_dbs, 10.0)
    p20 = percentile(frame_dbs, 20.0)
    p50 = percentile(frame_dbs, 50.0)
    p90 = percentile(frame_dbs, 90.0)
    return {
        "duration_s": len(samples) / sample_rate,
        "frames_used": float(len(frame_dbs)),
        "frames_total": float(n_frames),
        "rms_dbfs": overall_rms,
        "peak_dbfs": peak_db,
        "crest_db": peak_db - overall_rms,
        "p10_dbfs": p10,
        "p20_dbfs": p20,
        "p50_dbfs": p50,
        "p90_dbfs": p90,
        "gap_db": p90 - p20,
    }


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Print loudness stats and voice-to-quiet gap (frame RMS p90 minus p20 in dB) "
            "to verify processing did not bring up room echo."
        )
    )
    parser.add_argument("files", nargs="+", help="One or more audio/video files to analyse.")
    parser.add_argument(
        "--frame-ms",
        type=float,
        default=50.0,
        help="Non-overlapping RMS analysis window in milliseconds (default: 50).",
    )
    parser.add_argument(
        "--sample-rate",
        type=int,
        default=16000,
        help="Mono decode sample rate for RMS analysis in Hz (default: 16000).",
    )
    parser.add_argument(
        "--floor",
        type=float,
        default=-80.0,
        help="Ignore near-zero digital silence frames at or below this dBFS floor (default: -80).",
    )
    parser.add_argument(
        "--target",
        type=float,
        default=-14.0,
        help="Target integrated loudness (LUFS) for the suggested linear gain (default: -14).",
    )
    parser.add_argument(
        "-ss",
        "--start",
        type=float,
        default=0.0,
        help="Start offset in seconds (default: 0).",
    )
    parser.add_argument(
        "-t",
        "--duration",
        type=float,
        default=0.0,
        help="Seconds to analyse; 0 reads the entire file (default: 0).",
    )
    parser.add_argument(
        "--stream",
        default="a:0",
        help="Audio stream specifier without leading '0:' (default: a:0).",
    )
    parser.add_argument(
        "--no-loudnorm",
        action="store_true",
        help="Skip ffmpeg's EBU R128 loudnorm measurement pass.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    if args.frame_ms <= 0 or args.sample_rate <= 0:
        raise SystemExit("--frame-ms and --sample-rate must be positive.")
    if args.start < 0 or args.duration < 0:
        raise SystemExit("--start and --duration must be non-negative.")

    baseline_gap: float | None = None
    for idx, path in enumerate(args.files):
        samples = extract_pcm_s16(path, args.stream, args.sample_rate, args.start, args.duration)
        stats = compute_rms_stats(samples, args.sample_rate, args.frame_ms, args.floor)
        if idx == 0:
            baseline_gap = stats["gap_db"]
        else:
            print()
        print(f"== {path} ({stats['duration_s']:.2f} s, {int(stats['frames_used'])}/{int(stats['frames_total'])} frames @ {args.frame_ms:g} ms) ==")
        print(
            f"  rms: {stats['rms_dbfs']:.2f} dBFS | peak: {stats['peak_dbfs']:.2f} dBFS | "
            f"crest: {stats['crest_db']:.2f} dB"
        )
        print(
            f"  frame percentiles (dBFS): p10={stats['p10_dbfs']:.2f}  p20={stats['p20_dbfs']:.2f}  "
            f"p50={stats['p50_dbfs']:.2f}  p90={stats['p90_dbfs']:.2f}"
        )
        delta_str = ""
        if idx > 0 and baseline_gap is not None:
            delta_str = f"  (delta vs first: {stats['gap_db'] - baseline_gap:+.2f} dB)"
        print(f"  voice-to-quiet gap (p90 - p20): {stats['gap_db']:.2f} dB{delta_str}")

        if not args.no_loudnorm:
            ln = measure_loudnorm(path, args.stream, args.target, args.start, args.duration)
            gain = args.target - ln["input_i"]
            print(
                f"  loudnorm: I={ln['input_i']:.2f} LUFS | TP={ln['input_tp']:.2f} dBTP | "
                f"LRA={ln['input_lra']:.2f} LU | linear gain to {args.target:.1f} LUFS: {gain:+.2f} dB"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
