# vlaud

Batch-transcribe meeting recordings (German by default) with speaker diarization, speaker identification, and optional sentiment. Uses AssemblyAI as the daily driver; ships a self-host RunPod path as well.

## Quick start

```bash
git clone <this-repo> vlaud && cd vlaud
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt assemblyai boto3

cp .env.example .env
# Set ASSEMBLYAI_API_KEY in .env. Get one at https://www.assemblyai.com/dashboard/api-keys
set -a; source .env; set +a

# Transcribe one or more files. Output: recordings/<YYMMDD>_<basename>.md
.venv/bin/python transcribe_assemblyai.py /path/to/recording.m4a
```

The script auto-prefixes filenames with the audio's recording date (`YYMMDD_`), runs speaker diarization + identification, and writes a Markdown transcript matching the format in `recordings/`. Cost is ~$0.25/hr of audio (everything on, English; ~$0.23/hr for German since sentiment is English-only).

## Features

- **Speaker diarization** (always on)
- **Speaker identification** — maps `Speaker A/B/C` to actual names spoken aloud in the meeting (via AssemblyAI LLM Gateway). Disable with `--no-identify`; hint candidates with `--speakers "Alice,Bob"`.
- **Sentiment analysis** — automatically enabled when `--language en` (the API rejects it for non-English).
- **Keyterms boost** — auto-loaded from `keyterms.txt`. Add proper nouns and jargon AssemblyAI keeps mis-hearing.
- **YYMMDD prefix** — auto-renames audio + transcript based on the file's embedded `creation_time` tag.

## CLI

```
transcribe_assemblyai.py [audio ...]
  --language CODE         ISO 639-1; default 'de'
  --no-identify           Skip speaker identification pass
  --speakers "A,B,C"      Hint speaker names for identification
  --keyterms "term1,..."  Extra one-off keyterms (added to keyterms.txt)
  --keyterms-file PATH    Override path to the keyterms file
  --out-dir DIR           Override output directory
```

## Claude Code skills

This repo ships a `/transcribe` slash-command for [Claude Code](https://claude.com/claude-code) (at `.claude/skills/transcribe/SKILL.md`).

```
/transcribe ~/Downloads/some-recording.m4a              # uses source basename
/transcribe ~/Downloads/some-recording.m4a leads-sync   # copies to recordings/leads-sync.m4a, then YYMMDD-prefixes
```

The skill copies the file into `recordings/` (slugifying the optional title), invokes the pipeline with project defaults (German, diarization + identification, `keyterms.txt` boost), and reports back the output path + detected speakers.

## Self-host path

If you want to run VibeVoice ASR yourself on RunPod (not recommended for most users), see `docs/runpod.md`. You'll need a Docker registry account, a RunPod balance, and a tolerance for RunPod's image-pull cold-start lottery. Read the doc before committing.

## Detailed docs

See [AGENTS.md](AGENTS.md) for project layout, conventions, and topic guides. `CLAUDE.md` is a symlink.

## License

Not yet decided. Treat as personal-use until further notice.
