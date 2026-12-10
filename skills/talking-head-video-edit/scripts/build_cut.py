#!/usr/bin/env python3
"""Generate an ffmpeg filter_complex graph from an edit_plan.json file.

Reads {"segments": [{"start": float, "end": float, ...}]}, merges short adjacent gaps
(default < 0.8 s) to avoid choppy mid-sentence jump cuts, builds per-segment trims with
short audio fades, concatenates them, and prints the ffmpeg invocation using
`-/filter_complex <file>`.

In video+audio mode (default), input 0 is video (shifted by --offset so
video_t = audio_t + offset) and input 1 is audio on the edit plan's timeline.
In --audio-only mode, input 0 is audio.
"""

from __future__ import annotations

import argparse
import json
import shlex
import sys
from pathlib import Path

OSMO_FACE_GRADE = (
    "curves=m='0/0.022 0.08/0.055 0.16/0.148 0.34/0.445 0.55/0.655 0.80/0.86 1/0.97':interp=pchip,"
    "colorbalance=rs=-0.015:gs=-0.005:bs=0.01:rm=0.032:gm=-0.015:bm=-0.03:rh=0.01:gh=-0.005:bh=-0.01:pl=1,"
    "vibrance=intensity=0.10"
)

GRADE_PRESETS = {
    "osmo": OSMO_FACE_GRADE,
}


def reverb_safe_audio_chain(gain_db: float, sample_rate: int) -> str:
    return (
        "afftdn=nr=8:nf=-58,"
        "agate=threshold=0.02:ratio=2.2:range=0.15:attack=4:release=150:knee=3,"
        f"volume={gain_db:.2f}dB,"
        "alimiter=limit=0.84:attack=1:release=60:level=disabled,"
        f"aresample={sample_rate}"
    )


def load_segments(path: Path) -> list[tuple[float, float]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    raw_segments = data.get("segments")
    if not isinstance(raw_segments, list) or not raw_segments:
        raise SystemExit(f"{path}: expected a non-empty 'segments' array.")
    out: list[tuple[float, float]] = []
    for idx, item in enumerate(raw_segments):
        if not isinstance(item, dict) or "start" not in item or "end" not in item:
            raise SystemExit(f"{path}: segment {idx} is missing 'start' or 'end'.")
        start = float(item["start"])
        end = float(item["end"])
        if start < 0 or end <= start:
            raise SystemExit(f"{path}: segment {idx} has invalid bounds [{start}, {end}].")
        out.append((start, end))
    return out


def merge_short_gaps(segments: list[tuple[float, float]], merge_gap: float) -> list[tuple[float, float]]:
    merged = [segments[0]]
    for start, end in segments[1:]:
        prev_start, prev_end = merged[-1]
        gap = start - prev_end
        if 0.0 <= gap < merge_gap:
            merged[-1] = (prev_start, max(prev_end, end))
        else:
            merged.append((start, end))
    return merged


def resolve_grade(grade: str | None) -> str | None:
    if not grade:
        return None
    return GRADE_PRESETS.get(grade, grade)


def audio_trim_chain(
    src_label: str,
    dst_label: str,
    start: float,
    end: float,
    fade_in: float,
    fade_out: float,
) -> str:
    dur = end - start
    parts = [f"atrim={start:.3f}:{end:.3f}", "asetpts=PTS-STARTPTS"]
    fi = min(fade_in, dur * 0.5)
    fo = min(fade_out, dur * 0.5)
    if fi > 0:
        parts.append(f"afade=t=in:d={fi:.3f}")
    if fo > 0:
        st = max(0.0, dur - fo)
        parts.append(f"afade=t=out:st={st:.3f}:d={fo:.3f}")
    return f"[{src_label}]{','.join(parts)}[{dst_label}]"


def build_filter_graph(
    segments: list[tuple[float, float]],
    *,
    audio_only: bool,
    offset: float,
    crop: str | None,
    grade: str | None,
    fade_in: float,
    fade_out: float,
    sample_rate: int,
    channel_layout: str,
    afilter: str | None,
) -> str:
    n = len(segments)
    chains: list[str] = []
    a_input = "0:a" if audio_only else "1:a"
    a_fmt = f"aformat=sample_rates={sample_rate}:channel_layouts={channel_layout}"

    v_post_filters: list[str] = []
    if crop:
        v_post_filters.append(f"crop={crop}")
    resolved_grade = resolve_grade(grade)
    if resolved_grade:
        v_post_filters.extend(["format=gbrp16le", resolved_grade, "format=yuv420p"])

    if not audio_only:
        for idx, (start, end) in enumerate(segments):
            v_start = start + offset
            if v_start < 0:
                raise SystemExit(
                    f"Segment {idx} [{start:.3f}, {end:.3f}] shifts before video start "
                    f"({v_start:.3f} s) with --offset {offset:.3f}."
                )

    a_out_label = "ac" if afilter else "a"

    if n == 1:
        start, end = segments[0]
        if not audio_only:
            v_parts = [f"trim={start + offset:.3f}:{end + offset:.3f}", "setpts=PTS-STARTPTS", *v_post_filters]
            chains.append(f"[0:v:0]{','.join(v_parts)}[v]")
        chains.append(f"[{a_input}]{a_fmt}[as0]")
        chains.append(audio_trim_chain("as0", a_out_label, start, end, fade_in, fade_out))
    else:
        if not audio_only:
            v_labels = "".join(f"[vs{i}]" for i in range(n))
            chains.append(f"[0:v:0]split={n}{v_labels}")
        a_labels = "".join(f"[as{i}]" for i in range(n))
        chains.append(f"[{a_input}]{a_fmt},asplit={n}{a_labels}")

        concat_inputs: list[str] = []
        for i, (start, end) in enumerate(segments):
            if not audio_only:
                chains.append(f"[vs{i}]trim={start + offset:.3f}:{end + offset:.3f},setpts=PTS-STARTPTS[v{i}]")
                concat_inputs.append(f"[v{i}]")
            chains.append(audio_trim_chain(f"as{i}", f"a{i}", start, end, fade_in, fade_out))
            concat_inputs.append(f"[a{i}]")

        if audio_only:
            chains.append(f"{''.join(concat_inputs)}concat=n={n}:v=0:a=1[{a_out_label}]")
        else:
            v_out_label = "vc" if v_post_filters else "v"
            chains.append(f"{''.join(concat_inputs)}concat=n={n}:v=1:a=1[{v_out_label}][{a_out_label}]")
            if v_post_filters:
                chains.append(f"[vc]{','.join(v_post_filters)}[v]")

    if afilter:
        chains.append(f"[ac]{afilter}[a]")

    return ";\n".join(chains) + "\n"


def format_ffmpeg_command(
    fc_path: str,
    *,
    audio_only: bool,
    video_path: str,
    audio_path: str,
    out_path: str,
    sample_rate: int,
) -> str:
    if audio_only:
        argv = [
            "ffmpeg",
            "-y",
            "-i",
            audio_path,
            "-/filter_complex",
            fc_path,
            "-map",
            "[a]",
            "-c:a",
            "pcm_s16le",
            "-ar",
            str(sample_rate),
            out_path,
        ]
    else:
        argv = [
            "ffmpeg",
            "-y",
            "-i",
            video_path,
            "-i",
            audio_path,
            "-/filter_complex",
            fc_path,
            "-map",
            "[v]",
            "-map",
            "[a]",
            "-c:v",
            "libx264",
            "-preset",
            "slow",
            "-profile:v",
            "high",
            "-b:v",
            "12M",
            "-maxrate",
            "16M",
            "-bufsize",
            "24M",
            "-g",
            "15",
            "-keyint_min",
            "15",
            "-sc_threshold",
            "0",
            "-bf",
            "2",
            "-color_primaries",
            "bt709",
            "-color_trc",
            "bt709",
            "-colorspace",
            "bt709",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "320k",
            "-ar",
            str(sample_rate),
            "-ac",
            "2",
            "-movflags",
            "+faststart",
            out_path,
        ]
    return " ".join(shlex.quote(arg) for arg in argv)


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build an ffmpeg filter_complex file from edit_plan.json and print the ffmpeg command."
    )
    parser.add_argument("plan", type=Path, help="Path to edit_plan.json ({segments: [{start, end}]}).")
    parser.add_argument(
        "-o",
        "--output",
        required=True,
        help="Output path for the filter_complex file (use '-' to print graph to stdout).",
    )
    parser.add_argument(
        "--merge-gap",
        type=float,
        default=0.8,
        help="Merge adjacent segments separated by less than this many seconds (default: 0.8).",
    )
    parser.add_argument(
        "--offset",
        type=float,
        default=0.0,
        help="Seconds added to audio trim bounds for video input 0 (video_t = audio_t + offset; default: 0).",
    )
    parser.add_argument(
        "--crop",
        default=None,
        help="Optional ffmpeg crop geometry w:h:x:y applied to concatenated video.",
    )
    parser.add_argument(
        "--grade",
        default=None,
        help="Optional video grade run at gbrp16le: preset 'osmo' or a raw ffmpeg filter chain.",
    )
    parser.add_argument(
        "--fade-in",
        type=float,
        default=0.015,
        help="Per-segment audio fade-in duration in seconds (default: 0.015).",
    )
    parser.add_argument(
        "--fade-out",
        type=float,
        default=0.020,
        help="Per-segment audio fade-out duration in seconds (default: 0.020).",
    )
    parser.add_argument(
        "--sample-rate",
        type=int,
        default=48000,
        help="Output audio sample rate in Hz (default: 48000).",
    )
    parser.add_argument(
        "--channel-layout",
        default="stereo",
        help="Internal audio channel layout for aformat (default: stereo).",
    )
    audio_fx = parser.add_mutually_exclusive_group()
    audio_fx.add_argument(
        "--gain",
        type=float,
        default=None,
        help="Append the reverb-safe voice chain (afftdn, agate, linear gain in dB, alimiter).",
    )
    audio_fx.add_argument(
        "--afilter",
        default=None,
        help="Append a custom ffmpeg audio filter chain after concat.",
    )
    parser.add_argument(
        "--audio-only",
        action="store_true",
        help="Emit an audio-only graph reading input [0:a].",
    )
    parser.add_argument("--video", default="video.mp4", help="Video path used in the printed ffmpeg command.")
    parser.add_argument("--audio", default="audio.mov", help="Audio path used in the printed ffmpeg command.")
    parser.add_argument(
        "--out",
        default=None,
        help="Output media path used in the printed ffmpeg command (default: out.wav or out.mp4).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    if args.merge_gap < 0 or args.fade_in < 0 or args.fade_out < 0:
        raise SystemExit("--merge-gap, --fade-in, and --fade-out must be non-negative.")
    if args.sample_rate <= 0:
        raise SystemExit("--sample-rate must be positive.")

    raw_segments = load_segments(args.plan)
    segments = merge_short_gaps(raw_segments, args.merge_gap)
    afilter = reverb_safe_audio_chain(args.gain, args.sample_rate) if args.gain is not None else args.afilter

    graph = build_filter_graph(
        segments,
        audio_only=args.audio_only,
        offset=args.offset,
        crop=args.crop,
        grade=args.grade,
        fade_in=args.fade_in,
        fade_out=args.fade_out,
        sample_rate=args.sample_rate,
        channel_layout=args.channel_layout,
        afilter=afilter,
    )

    total_dur = sum(end - start for start, end in segments)
    merged_count = len(raw_segments) - len(segments)
    print(
        f"segments: {len(raw_segments)} -> {len(segments)} "
        f"(merged {merged_count} gap(s) < {args.merge_gap:.2f} s), kept duration: {total_dur:.2f} s",
        file=sys.stderr,
    )

    if args.output == "-":
        sys.stdout.write(graph)
        return 0

    out_fc = Path(args.output)
    out_fc.parent.mkdir(parents=True, exist_ok=True)
    out_fc.write_text(graph, encoding="utf-8")

    out_media = args.out or ("out.wav" if args.audio_only else "out.mp4")
    print(
        format_ffmpeg_command(
            args.output,
            audio_only=args.audio_only,
            video_path=args.video,
            audio_path=args.audio,
            out_path=out_media,
            sample_rate=args.sample_rate,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
