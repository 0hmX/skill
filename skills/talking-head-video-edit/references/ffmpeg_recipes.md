# FFmpeg Recipes

Verified presets and snippets referenced by [SKILL.md](../SKILL.md).

## Grab a framing still

```sh
ffmpeg -v error -y -ss 10 -i cam.MP4 -frames:v 1 -update 1 still.jpg
```

Upscale check when cropping to a wider 16:9 output:
- `scale_factor = output_width / crop_width`
- `linear_retained_pct = (crop_width / output_width) * 100`
- Example: `2096 px` green width scaled to `2560 px` (1440p) → `1.22×` upscale (`81.9%` retained, `18.1%` short of native width).

## Face-only grade (DJI Osmo Action 4, 10-bit, no key)

Run at `gbrp16le`, then convert to `yuv420p` on output:

```text
format=gbrp16le,curves=m='0/0.022 0.08/0.055 0.16/0.148 0.34/0.445 0.55/0.655 0.80/0.86 1/0.97':interp=pchip,colorbalance=rs=-0.015:gs=-0.005:bs=0.01:rm=0.032:gm=-0.015:bm=-0.03:rh=0.01:gh=-0.005:bh=-0.01:pl=1,vibrance=intensity=0.10,format=yuv420p
```

What it does: anchors blacks, lifts and warms skin midtones, removes slight green cast, and adds subtle vibrance (`0.10`).

## Face-only 1080p encode (29.97 fps SDR)

```sh
-c:v libx264 -preset slow -profile:v high \
-b:v 12M -maxrate 16M -bufsize 24M \
-g 15 -keyint_min 15 -sc_threshold 0 -bf 2 \
-color_primaries bt709 -color_trc bt709 -colorspace bt709 \
-pix_fmt yuv420p \
-c:a aac -b:a 320k -ar 48000 -ac 2 \
-movflags +faststart
```

## Green-screen composite (`composite.sh`)

DJI Osmo Action 4 environment preset (1440p30):

```sh
IN=~/Movies/DJI_clip.MP4 \
CROP=2560:1440:640:200 \
FPS=30000/1001 \
LO=4 HI=20 \
CUT=1 \
GRADE=osmo \
OW=2560 OH=1440 \
./composite.sh backgrounds/bg.png out.mp4
```

Key environment variables:
- `CROP`: `w:h:x:y` cropped from the camera frame and scaled to `OW×OH`. Re-measure whenever the camera moves.
- `FPS`: output frame rate (`30000/1001` for DJI Osmo 29.97 fps).
- `LO` / `HI`: green-excess range `g - (r + b)/2` mapped to alpha `1 → 0` (`4` / `20` for Osmo, `16` / `38` for iPhone/OBS).
- `CUT`: width fraction to keep (`0..1`); pixels to the right become background. Set `CUT=1` to keep the microphone visible.
- `MASK`: optional `OW×OH` grayscale PNG (white forces background), overrides `CUT` for exact mic shapes.
- `GRADE`: `osmo` (DJI Osmo Action 4), `1` (iPhone/OBS), or unset (raw key + basic despill).
- `VFRAMES`: exact output frame count, used by chunked renders.
- `VENC`: video encoder flag string (defaults to hardware `h264_videotoolbox -b:v 16M`).

Matte pipeline (8-bit `gbrp`):

```text
colorchannelmixer=rr=-0.5:rg=1:rb=-0.5:gr=-0.5:gg=1:gb=-0.5:br=-0.5:bg=1:bb=-0.5,extractplanes=g,lut=y='clip(255*(1-(val-4)/(20-4)),0,255)',erosion,gblur=sigma=1.2
```

`GRADE=osmo` subject chain (runs at `gbrp16le`; `despill` is 8-bit only so it runs last; paired with blurred background light wrap `sigma=22`, edge wrap blur `sigma=6`, wrap strength `0.14`, outer vignette `PI/7.5`, subtle temporal grain `c0s=2`):

```text
curves=m='0/0.022 0.08/0.055 0.16/0.148 0.34/0.445 0.55/0.655 0.80/0.86 1/0.97':interp=pchip,colorbalance=rs=-0.015:gs=-0.005:bs=0.01:rm=0.032:gm=-0.015:bm=-0.03:rh=0.01:gh=-0.005:bh=-0.01:pl=1,vibrance=intensity=0.10,vignette=angle=PI/6.0:x0=w*0.49:y0=h*0.32:dither=1,despill=type=green:mix=0.40:expand=0.03:red=-0.45:blue=0.25:brightness=-0.22
```

Resumable chunked face render (1800 frames per chunk, export `composite.sh` env vars first):

```sh
./face_chunks.sh face_2k.mp4 <offset_s> <total_s>
```

Picture-in-picture + full-frame layout (`yt.sh`; `segments.txt` lists `start end` in seconds where the face expands to full frame):

```sh
./yt.sh face_2k.mp4 obs_screen.mov segments.txt backgrounds/bg.png ~/Movies/youtube_0001.mp4
```

## YouTube 1440p30 SDR encode (composites)

```sh
-c:v libx264 -preset slow -profile:v high \
-b:v 16M -maxrate 24M -bufsize 32M \
-g 15 -keyint_min 15 -sc_threshold 0 -bf 2 \
-color_primaries bt709 -color_trc bt709 -colorspace bt709 \
-pix_fmt yuv420p \
-c:a aac -b:a 384k -ar 48000 -ac 2 \
-movflags +faststart
```

## Voice audio processing (reverb-safe)

Avoid `acompressor` and single-pass dynamic `loudnorm` in reverberant rooms — both lift room reflections between words.

1. Measure integrated loudness on the concatenated raw cut (`gain = -14.0 - input_i`):

```sh
ffmpeg -v info -i raw_cut.wav -af "loudnorm=I=-14:TP=-1:LRA=11:print_format=json" -f null -
```

2. Apply light denoise, gentle downward expansion on reverb tails, fixed linear gain, and peak limiting (replace `<gain>` with the computed dB offset):

```text
afftdn=nr=8:nf=-58,agate=threshold=0.02:ratio=2.2:range=0.15:attack=4:release=150:knee=3,volume=<gain>dB,alimiter=limit=0.84:attack=1:release=60:level=disabled,aresample=48000
```

Replace audio on an already-encoded video without re-encoding video:

```sh
ffmpeg -y -i video.mp4 -i raw_cut.wav \
  -map 0:v:0 -map 1:a:0 -c:v copy \
  -af "afftdn=nr=8:nf=-58,agate=threshold=0.02:ratio=2.2:range=0.15:attack=4:release=150:knee=3,volume=<gain>dB,alimiter=limit=0.84:attack=1:release=60:level=disabled,aresample=48000" \
  -c:a aac -b:a 320k -ar 48000 -ac 2 -movflags +faststart out.mp4
```

## Transcription (`whisper-cli`)

Convert audio to 16 kHz mono 16-bit PCM WAV first (also works around Python `wave` rejecting 24-bit extensible WAV):

```sh
ffmpeg -v error -y -vn -i obs.mov -ac 1 -ar 16000 -c:a pcm_s16le obs16k.wav
whisper-cli -m /path/to/ggml-base.en.bin -f obs16k.wav -ml 1 -osrt -otsv -of words
```

(`-ml 1` splits captions at word boundaries for timestamps; omit it for normal phrase `.srt` files.)

## `edit_plan.json` shape

```json
{
  "segments": [
    { "start": 9.76, "end": 12.84, "text": "Opening line." }
  ],
  "dropped": [
    { "start": 0.0, "end": 9.76, "reason": "Pre-roll silence" }
  ]
}
```

## Comparing head steadiness across takes

Compute mean absolute pixel difference between consecutive downscaled grayscale frames (lower = steadier delivery):

```sh
python3 - <<'EOF'
import subprocess, sys
w, h = 160, 90
cmd = ["ffmpeg", "-v", "error", "-i", sys.argv[1], "-vf", f"fps=5,scale={w}:{h},format=gray", "-f", "rawvideo", "-"]
raw = subprocess.check_output(cmd)
n = w * h
frames = [raw[i:i+n] for i in range(0, len(raw) - (len(raw) % n), n)]
diffs = [sum(abs(a - b) for a, b in zip(f1, f2)) / n for f1, f2 in zip(frames, frames[1:])]
print(f"frames={len(frames)} mean_abs_diff={sum(diffs)/len(diffs):.2f}")
EOF
```

Pass the clip path as an argument (`python3 - clip.mp4 <<'EOF' ...`).
