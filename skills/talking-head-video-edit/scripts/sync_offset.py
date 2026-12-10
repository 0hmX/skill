#!/usr/bin/env python3
"""Measure audio sync offset between two media files via RMS envelope cross-correlation.

Extracts mono PCM via ffmpeg, builds a 100 Hz (configurable) RMS envelope for each
input, and returns the lag maximizing cross-correlation using the convention:

    file1_t = file2_t + offset

Example: when file1 is camera video and file2 is separate mic audio, an offset of
-1.840 s means the event at 9.760 s in the mic track occurs at 7.920 s in the video
track (pass --offset -1.840 to build_cut.py).
"""

from __future__ import annotations

import argparse
import array
import cmath
import math
import subprocess
import sys

try:
    import numpy as np  # type: ignore[import-not-found]
except ImportError:
    np = None


def extract_pcm_s16(
    path: str,
    stream: str,
    sample_rate: int,
    start: float,
    duration: float,
) -> bytes:
    cmd = ["ffmpeg", "-v", "error", "-i", path, "-vn"]
    if start > 0:
        cmd += ["-ss", f"{start:.6f}"]
    if duration > 0:
        cmd += ["-t", f"{duration:.6f}"]
    cmd += [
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
    return proc.stdout[:usable]


def next_pow2(n: int) -> int:
    return 1 << (n - 1).bit_length()


def _fft_radix2(buf: list[complex], inverse: bool = False) -> None:
    """In-place iterative Cooley-Tukey radix-2 FFT (used when numpy is unavailable)."""
    n = len(buf)
    j = 0
    for i in range(1, n):
        bit = n >> 1
        while j & bit:
            j ^= bit
            bit >>= 1
        j ^= bit
        if i < j:
            buf[i], buf[j] = buf[j], buf[i]

    sign = 2.0 * math.pi if inverse else -2.0 * math.pi
    length = 2
    while length <= n:
        half = length >> 1
        w_step = cmath.exp(complex(0.0, sign / length))
        for start in range(0, n, length):
            w = 1.0 + 0.0j
            for k in range(half):
                u = buf[start + k]
                v = buf[start + k + half] * w
                buf[start + k] = u + v
                buf[start + k + half] = u - v
                w *= w_step
        length <<= 1

    if inverse:
        inv_n = 1.0 / n
        for i in range(n):
            buf[i] *= inv_n


def rms_envelope_numpy(raw: bytes, step: int):
    samples = np.frombuffer(raw, dtype="<i2").astype(np.float64)
    n_frames = samples.size // step
    if n_frames == 0:
        raise SystemExit("Audio excerpt is shorter than one envelope frame.")
    frames = samples[: n_frames * step].reshape(n_frames, step)
    return np.sqrt(np.mean(frames * frames, axis=1))


def rms_envelope_stdlib(raw: bytes, step: int) -> list[float]:
    samples = array.array("h")
    samples.frombytes(raw)
    if sys.byteorder != "little":
        samples.byteswap()
    n_frames = len(samples) // step
    if n_frames == 0:
        raise SystemExit("Audio excerpt is shorter than one envelope frame.")
    inv_step = 1.0 / step
    env = [0.0] * n_frames
    for i in range(n_frames):
        off = i * step
        chunk = samples[off : off + step]
        env[i] = math.sqrt(sum(x * x for x in chunk) * inv_step)
    return env


def best_lag(
    raw1: bytes,
    raw2: bytes,
    step: int,
    max_lag_frames: int | None,
) -> tuple[int, float, int, int]:
    """Return (lag_frames, normalized_corr, n1, n2) maximizing sum_k e1[k + lag] * e2[k]."""
    if np is not None:
        e1 = rms_envelope_numpy(raw1, step)
        e2 = rms_envelope_numpy(raw2, step)
        n1, n2 = int(e1.size), int(e2.size)
        e1 = e1 - float(np.mean(e1))
        e2 = e2 - float(np.mean(e2))
        norm = math.sqrt(float(np.dot(e1, e1)) * float(np.dot(e2, e2)))
        if norm == 0.0:
            raise SystemExit("One of the audio tracks is completely silent in the analysed window.")
        n_fft = next_pow2(n1 + n2 - 1)
        corr_circ = np.fft.irfft(np.fft.rfft(e1, n=n_fft) * np.conj(np.fft.rfft(e2, n=n_fft)), n=n_fft)
        min_overlap = max(1, min(n1, n2) // 4)
        lo = -(n2 - min_overlap)
        hi = n1 - min_overlap
        if max_lag_frames is not None:
            lo = max(lo, -max_lag_frames)
            hi = min(hi, max_lag_frames)
        if lo > hi:
            raise SystemExit("Overlap window is empty for the requested --max-lag.")
        lags = np.arange(lo, hi + 1)
        vals = corr_circ[lags % n_fft]
        idx = int(np.argmax(vals))
        lag = int(lags[idx])
        return lag, float(vals[idx]) / norm, n1, n2

    e1 = rms_envelope_stdlib(raw1, step)
    e2 = rms_envelope_stdlib(raw2, step)
    n1, n2 = len(e1), len(e2)
    m1 = sum(e1) / n1
    m2 = sum(e2) / n2
    e1 = [x - m1 for x in e1]
    e2 = [x - m2 for x in e2]
    norm = math.sqrt(sum(x * x for x in e1) * sum(x * x for x in e2))
    if norm == 0.0:
        raise SystemExit("One of the audio tracks is completely silent in the analysed window.")
    n_fft = next_pow2(n1 + n2 - 1)
    f1 = [complex(x, 0.0) for x in e1] + [0.0j] * (n_fft - n1)
    f2 = [complex(x, 0.0) for x in e2] + [0.0j] * (n_fft - n2)
    _fft_radix2(f1, inverse=False)
    _fft_radix2(f2, inverse=False)
    prod = [a * b.conjugate() for a, b in zip(f1, f2)]
    _fft_radix2(prod, inverse=True)

    min_overlap = max(1, min(n1, n2) // 4)
    lo = -(n2 - min_overlap)
    hi = n1 - min_overlap
    if max_lag_frames is not None:
        lo = max(lo, -max_lag_frames)
        hi = min(hi, max_lag_frames)
    if lo > hi:
        raise SystemExit("Overlap window is empty for the requested --max-lag.")
    best_l = lo
    best_v = -math.inf
    for lag in range(lo, hi + 1):
        val = prod[lag % n_fft].real
        if val > best_v:
            best_v = val
            best_l = lag
    return best_l, best_v / norm, n1, n2


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Compute audio offset between file1 and file2 using 100 Hz RMS envelope "
            "cross-correlation. Reports offset where file1_t = file2_t + offset."
        )
    )
    parser.add_argument("file1", help="First media file (typically camera video, input 0).")
    parser.add_argument("file2", help="Second media file (typically mic audio, input 1).")
    parser.add_argument(
        "-ss",
        "--start",
        type=float,
        default=0.0,
        help="Start offset (seconds) into both files before reading audio (default: 0).",
    )
    parser.add_argument(
        "-t",
        "--duration",
        type=float,
        default=120.0,
        help="Seconds of audio to analyse from each file; 0 reads the entire file (default: 120).",
    )
    parser.add_argument(
        "--sample-rate",
        type=int,
        default=16000,
        help="Mono decode sample rate in Hz (default: 16000).",
    )
    parser.add_argument(
        "--env-rate",
        type=int,
        default=100,
        help="RMS envelope rate in Hz; must divide --sample-rate (default: 100).",
    )
    parser.add_argument(
        "--max-lag",
        type=float,
        default=None,
        help="Optional symmetric search limit in seconds.",
    )
    parser.add_argument(
        "--stream1",
        default="a:0",
        help="Audio stream specifier for file1 without leading '0:' (default: a:0).",
    )
    parser.add_argument(
        "--stream2",
        default="a:0",
        help="Audio stream specifier for file2 without leading '0:' (default: a:0).",
    )
    parser.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        help="Print only the offset in seconds (signed float).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    if args.sample_rate <= 0 or args.env_rate <= 0:
        raise SystemExit("--sample-rate and --env-rate must be positive.")
    if args.sample_rate % args.env_rate != 0:
        raise SystemExit("--env-rate must evenly divide --sample-rate.")
    if args.start < 0 or args.duration < 0:
        raise SystemExit("--start and --duration must be non-negative.")
    if args.max_lag is not None and args.max_lag < 0:
        raise SystemExit("--max-lag must be non-negative.")

    step = args.sample_rate // args.env_rate
    raw1 = extract_pcm_s16(args.file1, args.stream1, args.sample_rate, args.start, args.duration)
    raw2 = extract_pcm_s16(args.file2, args.stream2, args.sample_rate, args.start, args.duration)
    max_lag_frames = None if args.max_lag is None else round(args.max_lag * args.env_rate)

    lag_frames, score, n1, n2 = best_lag(raw1, raw2, step, max_lag_frames)
    offset = lag_frames / args.env_rate

    if args.quiet:
        print(f"{offset:+.3f}")
        return 0

    sign = "+" if offset >= 0 else "-"
    backend = "numpy" if np is not None else "stdlib-fft"
    print(f"offset: {offset:+.3f} s (file1_t = file2_t {sign} {abs(offset):.3f})")
    print(
        f"score:  {score:.4f} (analysed {n1 / args.env_rate:.2f} s vs {n2 / args.env_rate:.2f} s "
        f"at {args.env_rate} Hz via {backend})"
    )
    print(f"hint:   pass --offset {offset:.3f} to build_cut.py (video input 0, audio input 1)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
