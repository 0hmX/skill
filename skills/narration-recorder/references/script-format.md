# Script format

The recorder turns a Markdown or plain-text file into **blocks**. A block is one recording, made of one or more paragraphs. The parser is in `app/server.ts` (`parseScript`). Run `bun app/server.ts check <file>` to see exactly what it reads.

## Plain format (simplest)

Every prose paragraph becomes its own block. Headings start chapters.

```markdown
# My video                      ← the first `#` heading is the document title, not a chapter

## The problem                  ← chapter 1

So here's what kept going wrong.    ← block 1.1
It took me a week to notice.        ← same paragraph, same block

**VISUAL:** slow zoom on the board  ← shown above the next block as an "On screen" cue, never read

And that's why the clock dips.      ← block 1.2

> Note to self: re-check this number.  ← skipped (quotes are notes)

## Appendix                     ← skipped, along with "Revision log", "Notes", "References", "Changelog"
```

## Marked format (for long scripts with visuals)

Use this when a block should hold several paragraphs, or when visual cues and notes sit between the spoken lines. As soon as a file contains one `**NARRATION…:**` line, only text inside NARRATION blocks is read.

```markdown
## 3. Reading the plot          ← "3." makes this chapter 3

**VISUAL:** the result plot, 24 lines

[TERM: overshoot — going above the supply. Cue: "overshoot"]   ← skipped

**NARRATION 3.1:**              ← block 3.1 (the number is optional: `**NARRATION:**` auto-numbers)
`3.1.1` First paragraph.       ← optional paragraph ids, shown small in the prompter
`3.1.2` Second paragraph.

**VISUAL:** zoom on the clock   ← ends block 3.1
```

A block ends at the next `**VISUAL:**` line, heading, or `---`.

## Always skipped

These are never read aloud:
- `**VISUAL:**` cues (shown as "On screen")
- lines that are just `[...]`
- `>` quotes, tables, code fences, HTML comments
- `### sub-headings`
- in the plain format only, `**Label:** …` production notes

## Keep block ids stable

Takes are stored per block id, for example `takes/3.1/take-001.webm`. Auto-numbered ids shift when you insert a paragraph above them. The recorder notices because it stores a hash of each block's text, and marks the affected blocks with a yellow "!" (script changed since this take). Still, number your blocks (`**NARRATION 3.1:**`) once you have started recording a long script.

## Pronunciation hints

Square brackets inside a sentence are shown small and grey, as a reading hint: `ngspice [N G spice]`.
