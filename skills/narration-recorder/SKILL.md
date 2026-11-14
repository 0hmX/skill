---
name: narration-recorder
description: Local teleprompter that records camera + mic one script block at a time, saves every take to disk as it records, and exports an edit list. Use this skill whenever the user wants to record a video script, voice-over, narration, YouTube talking-head or course lesson from a written script, or wants to set up, check, add to or export a "narration recorder" project. Also use it when asked to get a script "ready to record", or to see recording progress such as which blocks are done or how many minutes are left, even if the user doesn't name the tool.
---

# Narration Recorder

A local web app (Bun server + one page) for reading a script aloud on camera, block by block:
- teleprompter text that auto-scrolls at reading speed;
- Space to record or stop, P to pause, M to mark a fluffed line;
- Enter to keep a take, R to redo it (the old take is kept on disk, marked rejected);
- an export of the chosen takes in script order, ready for ffmpeg or an editor.

Everything runs on `127.0.0.1`. The page only accepts requests from itself.

The app lives in this skill's `app/` folder. User data lives in `~/NarrationRecorder/`, or `$NR_HOME` if set:
- `projects.json`: the list of projects;
- `projects/<slug>/takes/<block>/take-NNN.webm`: the takes;
- `takes.json`: which take is chosen for each block, plus fluff and pause marks.

## Commands

Run from anywhere. `R` below is this skill's folder (resolve it from where you read this file):

```sh
bun R/app/server.ts check  /abs/path/script.md            # how the script splits into blocks: count, words, minutes, first blocks
bun R/app/server.ts add    --name "My video" --script /abs/path/script.md [--slug my-video]
bun R/app/server.ts list                                  # every project with kept / total blocks and minutes left
bun R/app/server.ts status <slug>                         # missing blocks, blocks whose text changed since their take
bun R/app/server.ts export <slug>                         # writes takes/export/{chosen-takes.txt, blocks.csv, missing.txt}
bun R/app/server.ts open   [slug]                         # start the server if needed and open the browser
bun R/app/server.ts stop
```

The user can also click **Narration Recorder** in Launchpad or Spotlight. It starts the server and opens the page. Clicking its Dock icon reopens the page, and quitting the app stops the server it started. If the app is missing or the skill folder moved, run `bash R/scripts/install-launcher.sh`.

The server port is 5400 (`NR_PORT` to change it). It needs `bun`; `ffmpeg` and `ffprobe` clean up each take.

## Getting a script ready to record

1. **Check how it splits:** run `check` on the script. Read [references/script-format.md](references/script-format.md) if the split looks wrong. Two formats work:
   - **Plain:** every paragraph is a block.
   - **Marked:** `**NARRATION 1.2:**` blocks with `**VISUAL:**` cues between them.

   A block is one take. Aim for blocks the user can read in one go without stumbling, about 20 s to 2 min. Merge tiny ones and split long ones, and ask before restructuring their script.
2. **Register it:** use `add` with an absolute path. The script stays where it is, so edits the user makes later show up on reload. Don't copy it unless they ask.
3. **Open it:** run `open <slug>` and tell the user the keys: Space record/stop, P pause, M mark fluff, Enter keep, R redo, ←/→ change block, [ and ] change scroll speed.

Before recording, mention:
- **Browser:** Chrome or another Chromium browser records best. Safari takes may stay raw.
- **Disk:** 1080p is about 40 MB a minute, so a 100-minute script is about 4 GB before retakes. The sidebar shows free space.

## Checking progress, and the edit

- **Progress:** `status <slug>` lists the missing blocks and `changedSinceTake`, which is blocks whose text was edited after their take. Those takes no longer match the script; suggest re-recording them.
- **Export:** `export <slug>` writes:
  - `chosen-takes.txt`, an ffmpeg concat list (`ffmpeg -f concat -safe 0 -i chosen-takes.txt -c copy out.webm`);
  - `blocks.csv`, with each block's start time in the joined file, its fluff and pause marks, and its visual cue;
  - `missing.txt`.

  Marks tell the editor where to cut: a `fluff@12.3s 4.2.1` mark means the speaker tripped there and restarted the sentence.

## When something goes wrong

The design goal is that a take is never lost, so check these before telling the user a take is gone:
- **Unfinished recording:** a tab closed or a browser crash leaves `takes/<block>/.parts/<session>.part`. The page offers to save it on the next load.
- **Raw take:** a take whose cleanup failed is kept as `take-NNN.raw.webm` and shows a ⚠ warning.
- **Rejected take:** R doesn't delete anything; the take is still listed and can be chosen again.
- **Damaged index:** if `takes.json` is damaged, the server refuses to write rather than guess. Move the file aside and the server rebuilds the index from the files on disk, but which take was chosen has to be picked again.
- **Server log:** `~/NarrationRecorder/server.log` when started from the app.

Never delete anything under `~/NarrationRecorder` without the user's explicit yes. It holds their face and voice recordings.
