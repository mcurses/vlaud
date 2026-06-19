---
name: transcribe
description: Transcribe one or more audio files via AssemblyAI using vlaud's defaults (German, speaker diarization + identification, keyterms boost from keyterms.txt, YYMMDD_ filename prefix). Invoke when the user provides audio file paths and asks for a transcript.
---

# /transcribe

Run the AssemblyAI pipeline on one or more audio files.

## When this fires

The user provides a path to an audio file (`.m4a`, `.wav`, `.mp3`, etc.) and asks for a transcript, summary, "transcribe this", or similar. Default language is German; the user can override with English.

## What to do

1. **Confirm the file path exists** with `ls -la "<path>"`. If it's outside the repo (`~/Downloads`, `~/Desktop`, ...), copy it to `recordings/` first using the basename the user wants (default: keep the source basename; if the user specified a name like "leads-sync-meeting", use that). Don't rename inside the script — the pipeline auto-prefixes with YYMMDD from the m4a's embedded creation date.

2. **Source `.env`** to make `ASSEMBLYAI_API_KEY` available:
   ```bash
   set -a; source .env; set +a
   ```

3. **Run the pipeline** with the venv Python:
   ```bash
   .venv/bin/python transcribe_assemblyai.py "recordings/<basename>.m4a"
   ```

   Common flags:
   - `--language en` for English audio (also enables sentiment analysis automatically)
   - `--speakers "Alice,Bob"` when the user names participants
   - `--keyterms "Foo,Bar"` for one-off vocabulary additions (persistent ones go in `keyterms.txt`)
   - `--no-identify` only if the user explicitly wants to skip the speaker-naming pass

4. **Long files run in the background** (Bash with `run_in_background=true`, timeout `1800000`). Watch the output file for `DONE:` to know when it finishes.

5. **Report back** the output path (`recordings/<YYMMDD>_<basename>.md`) and the unique speakers found. Use `/usr/bin/grep` (not `grep`) when listing speakers — the user's Homebrew grep alias has a `-G` flag issue in this shell.

## Pricing context (informational)

~$0.21/hr of audio for the base transcribe, +$0.02/hr each for diarization and sentiment. A 60-min meeting in German costs about $0.23 plus a few cents for the LLM Gateway speaker-ID pass.

## Don't

- Don't re-transcribe a file just to fix a misspelled keyterm. Add the term to `keyterms.txt` for next time, and let the user `:%s` the existing transcript.
- Don't strip the YYMMDD prefix from existing filenames.
- Don't pass `sentiment_analysis=True` to a non-English transcript — the API will reject it.
- Don't reach for the RunPod self-host path unless the user explicitly asks. AssemblyAI is the daily driver; the self-host path is documented in `docs/runpod.md` but is fragile and expensive in debug time.
