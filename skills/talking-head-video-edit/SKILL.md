---
name: talking-head-video-edit
description: End-to-end editing workflow and ffmpeg scripts for talking-head and YouTube videos, including DJI Osmo or action-cam + OBS dual-system recordings, green-screen compositing, face-only script cuts, retake and false-start removal, syncing camera video to separate mic audio, crop/framing or zoom/upscale checks, take comparisons, and fixing echo, noise, or loudness on voice tracks. Use this skill whenever the user wants to edit a talking-head video, sync an external camera clip with an OBS or separate microphone recording, key out a green screen, tighten pauses or drop bad takes from a script recording, check whether a crop zoomed or upscaled the image, compare multiple recorded takes, or clean up and level voice audio without boosting room reverb — even if they never mention a skill.
---

# Talking-Head Video Edit

Downstream companion to `narration-recorder` (record → edit). Covers both dual-system recordings (camera video + separate mic recorded in OBS) and pre-joined takes exported from `narration-recorder`.

`R` below is this skill's folder (resolve it from where you read this file). Exact ffmpeg filter chains, composite variables, and encode flags live in [references/ffmpeg_recipes.md](references/ffmpeg_recipes.md).

## Workflow

Follow these steps in order, skipping only what the output type doesn't need (for example, skip sync on single-source clips and skip keying for face-only videos).

### 1. Ingest

- **Action camera (DJI Osmo Action 4):** shoots 3840×2160 HEVC 10-bit at 29.97 fps (`30000/1001`) under `/Volumes/Untitled/DCIM/DJI_001/DJI_<timestamp>_<NNNN>_D.MP4`. Copy source clips onto local disk before touching them — SD cards can eject mid-encode and waste a long render. (USB webcam mode is capped at 1080p30; record to the card for 4K 10-bit.)
- **Separate mic (OBS):** usually saved at `~/Movies/YYYY-MM-DD HH-MM-SS.mov`. Prefer the OBS mic track over the camera mic unless the user explicitly asks for camera audio.
- **`narration-recorder` exports:** start from the concatenated `chosen-takes.txt` file and use `blocks.csv` fluff marks (`fluff@12.3s`) as candidate restart points in step 5.

### 2. Sync camera video to separate mic audio

Start/stop timing drifts between devices every session (real observed offsets: `-0.04 s`, `+0.94 s`, `-1.84 s`), so measure every pair instead of reusing a previous offset.

```sh
python3 R/scripts/sync_offset.py cam.MP4 obs.mov --duration 120
```

The script extracts 16 kHz mono PCM via `ffmpeg` and cross-correlates 100 Hz RMS envelopes (limiting to `--duration 120` keeps multi-gigabyte clips fast; pass `--duration 0` to scan the whole file).

Sign convention: `video_t = audio_t + OFF`. An OBS timeline slice `[a, b]` maps to `[a + OFF, b + OFF]` in the camera file. Pass `OFF` straight to `build_cut.py --offset`.

### 3. Check framing and crop

Camera placement shifts between shoots, so pull a fresh still before setting a crop (`-update 1` is required by current `ffmpeg` for a single image):

```sh
ffmpeg -v error -y -ss 10 -i cam.MP4 -frames:v 1 -update 1 still.jpg
```

- **Green-screen composite:** maximum 16:9 crop is bounded by the green backdrop width in the frame. Native 1440p needs at least 2560 px of clean green width. If the backdrop is narrower, cropping forces an upscale — calculate `output_width / crop_width` and tell the user both the factor and pixel-width loss percentage (for example, `2096 px → 2560 px` is `1.22×`, using 81.9% of target linear resolution). Prefer native output resolution when possible.
- **Face-only (no green screen):** crop native `1920:1080` directly out of 4K (for example `crop=1920:1080:1000:500`) with comfortable headroom above the hair.
- When asked "did you zoom or upscale?", answer directly with `crop_width` versus `output_width`.

### 4. Choose the visual pipeline

- **Green-screen composite** (project folder containing `composite.sh`, `yt.sh`, `face_chunks.sh`, `masks/`, `backgrounds/`):
  - For DJI Osmo Action 4 footage, set `FPS=30000/1001 LO=4 HI=20 CUT=1 GRADE=osmo OW=2560 OH=1440` (see [references/ffmpeg_recipes.md](references/ffmpeg_recipes.md)). `CUT=1` leaves the microphone visible; pass a narrower `CUT` fraction or a `MASK=<grey.png>` to hide it.
  - Keep the color chain in 16-bit (`gbrp16le`) until `despill`, which only handles 8-bit — putting `despill` last preserves 10-bit highlight and skin gradations.
  - For long composites, render in resumable 1800-frame chunks with `face_chunks.sh` so an interruption does not discard hours of keying.
  - If combining screen capture + face-in-a-box with full-frame face switches, feed the synced composite into `yt.sh` with a `segments.txt` of `start end` seconds.
  - When the user asks whether a key looks worse or fine, save and show side-by-side before/after stills rather than judging from numbers alone.
- **Face-only crop** (script runs or "just show the face" edits with no screen recording):
  - Crop `1920:1080` native from 4K and apply the 16-bit Osmo grade without vignette or despill (`build_cut.py --crop ... --grade osmo`, exact expression in [references/ffmpeg_recipes.md](references/ffmpeg_recipes.md)).

### 5. Cut retakes and false starts (script videos)

1. **Transcribe the mic track** with `whisper-cli` (`ggml-base.en`) to generate word-level timestamps (`words.tsv`) and `.srt` (see [references/ffmpeg_recipes.md](references/ffmpeg_recipes.md)).
2. **Draft `edit_plan.json`:** compare the transcript against the written script and write `{"segments": [{"start": ..., "end": ..., "text": ...}], "dropped": [{"start": ..., "end": ..., "reason": ...}]}`, keeping the last clean delivery of each line and dropping false starts, restarts, and long reading pauses. When running in an orchestrator that supports delegating to a second strong reasoning model, this cross-check benefits from a fresh pass with high reasoning effort.
3. **Verify cut edges before encoding:**
   - Re-transcribe each kept segment independently so clipped initial breaths or trailing consonants surface immediately.
   - Check audio energy at segment boundaries to avoid cutting mid-word or catching a lip click right before a line.
   - Merge gaps shorter than `0.8 s` (`--merge-gap 0.8` in `build_cut.py`). Cutting tiny intra-sentence pauses creates jarring jump cuts with almost no runtime savings.
4. **Emit an audio-only cut first** so step 6 measures loudness and echo on the actual kept speech rather than minutes of pre-roll silence:

```sh
python3 R/scripts/build_cut.py edit_plan.json -o afc.txt --audio-only --audio obs.mov --out raw_cut.wav
```

5. **Run filter graphs with `-/filter_complex <file>`:** current `ffmpeg` removed `-filter_complex_script` in favor of the `-/<option> <file>` syntax. `build_cut.py` inserts 15 ms fade-ins and 20 ms fade-outs on every cut segment to prevent clicks without softening word attacks.

### 6. Process voice audio (avoid boosting room echo)

Target around **-14 LUFS** integrated loudness and true peak **≤ -1 dBTP**, keeping noise reduction light so the voice stays natural.

- **Skip compressors and dynamic `loudnorm` in reverberant rooms.** Both reduce dynamic range by turning up quiet gaps between words — which turns up the room echo right behind them. On a real recording, `acompressor` + dynamic `loudnorm` dropped the voice-to-quiet gap from `27.5 dB` raw down to `22.3 dB` and made reverb noticeably distracting.
- **Use expansion + fixed linear gain instead.** Run a gentle denoiser, a light downward expander to tuck reverb tails down slightly between phrases, a single constant gain offset computed from a `loudnorm` measurement pass (`gain = target_lufs - measured_i`), and a transparent peak limiter to catch isolated transients (`afftdn → agate → volume → alimiter → aresample=48000`; full chain in [references/ffmpeg_recipes.md](references/ffmpeg_recipes.md)). On the same recording, that lifted the gap from `27.5 dB` to `30.8 dB`.
- **Measure before and after** with `voice_echo_gap.py`, which prints loudness stats, suggested linear gain for `-14 LUFS`, and the voice-to-quiet gap (`p90 − p20` frame RMS in dB):

```sh
python3 R/scripts/voice_echo_gap.py raw_cut.wav
# ...build and render final cut with --gain <suggested_dB>...
python3 R/scripts/voice_echo_gap.py raw_cut.wav final.mp4
```

Confirm the gap held steady or increased (compare files covering the exact same timeline and flags). If echo shrinks the gap, relax or drop any compression before tuning gate thresholds harder.

- **Re-run `whisper-cli` on the processed audio** to confirm the expander did not swallow soft trail-off words.
- When a room still rings audibly, mention placing soft furnishings (blanket, rug, curtains, acoustic panel) near the mic — killing reflections at the source outperforms heavier filtering.

### 7. Build and encode the final video

Generate the full filter graph (grading runs after `concat`, so dropped footage is not graded):

```sh
python3 R/scripts/build_cut.py edit_plan.json -o fc.txt \
  --video cam.MP4 --audio obs.mov --offset -1.84 \
  --crop 1920:1080:1000:500 --grade osmo --gain <dB> \
  --out ~/Movies/script_<name>.mp4
```

Execute the printed `ffmpeg` command (or follow the 1440p30 YouTube encode parameters in [references/ffmpeg_recipes.md](references/ffmpeg_recipes.md) for green-screen outputs). Key encode invariants: `libx264 -preset slow -profile:v high`, closed half-second GOP (`-g 15 -keyint_min 15 -sc_threshold 0 -bf 2` for 29.97 fps), explicit `bt709` color tags so players don't shift skin tones, `yuv420p`, AAC 48 kHz, and `-movflags +faststart`.

### 8. Report, compare takes, and clean up

- **Output paths:** save green-screen videos to `~/Movies/youtube_<NNNN>.mp4` and face-only edits to `~/Movies/script_<name>.mp4`.
- **Deliver cleanly:** share only the final clip (plus comparison stills when keying or grading was requested). Briefly summarize:
  - measured sync offset (`OFF`)
  - crop dimensions vs output dimensions (and upscale factor, if any)
  - integrated loudness, true peak, and raw → final voice-to-quiet gap
  - segment count after gap merging and final duration
  - any lines present in one take and missing in another
  - words `whisper-cli` misheard (names, jargon) so the user can spot-check those spots by ear
- **Comparing multiple takes:** measure head steadiness using mean absolute frame difference on downscaled grayscale frames (recipe in [references/ffmpeg_recipes.md](references/ffmpeg_recipes.md); lower is steadier — e.g. `1.58` vs `3.33`, since large head swings move off-axis and shift mic tone). Weigh steadiness alongside loudness range, echo gap, missing lines, and verbal slips.
- **Deletions:** confirm with the user and list exact paths before deleting SD-card clips or prior renders.
- **Publishing hygiene:** commit only background assets to a background repository — keep local scripts and per-session mic masks local. Strip personal names, emails, usernames, and absolute home directory paths from anything public.

## Shell and tool gotchas

- **zsh parameter expansion:** `$VAR[...]` parses as a subscript — write `${VAR}`. `$5:l` triggers a lowercase modifier — write `${5}`. Quote ffmpeg pad labels like `'[v]'` and `'[a]'` so zsh does not treat brackets as globs.
- **Single-frame `ffmpeg` export:** include `-update 1` alongside `-frames:v 1`.
- **Filter-graph files:** pass `-/filter_complex fc.txt` instead of the removed `-filter_complex_script`.
- **Python `wave` module:** rejects 24-bit extensible WAV files. Convert with `ffmpeg -c:a pcm_s16le` first.
