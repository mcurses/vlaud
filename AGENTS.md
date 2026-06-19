# vlaud — for coding agents

A small CLI for batch-transcribing meeting recordings (German default) with speaker diarization, speaker identification, and optional sentiment analysis. The daily driver is **AssemblyAI** via `transcribe_assemblyai.py`. A self-hosted **RunPod + VibeVoice-ASR** path also exists but is documented as fragile (see `docs/runpod.md`).

## Setup (clean clone → first transcript in 2 minutes)

```bash
git clone <this-repo> vlaud && cd vlaud
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt assemblyai boto3
cp .env.example .env
# Edit .env — at minimum set ASSEMBLYAI_API_KEY (https://www.assemblyai.com/dashboard/api-keys)

set -a; source .env; set +a
.venv/bin/python transcribe_assemblyai.py /path/to/recording.m4a
# Writes recordings/<YYMMDD>_<basename>.md
```

That's enough to use the tool. Everything below is for understanding it.

## Default behavior of `transcribe_assemblyai.py`

For every audio passed in:

1. **Auto-rename** based on the file's embedded `creation_time` tag (m4a from Voice Memos): `foo.m4a` → `recordings/<YYMMDD>_foo.m4a` (and matching `.md`). Files already starting with `^\d{6}_` are left alone.
2. **Transcribe** with `speech_models=["universal-3-pro", "universal-2"]`, `speaker_labels=True`, `language_code="de"` (override with `--language en`).
3. **Sentiment analysis** is enabled only when `--language en` — AssemblyAI's sentiment add-on is English-only; the API rejects the request for German with `"models are not available in this language: sentiment_analysis"`.
4. **Keyterms boost** from `keyterms.txt` (one term per line, `#` for comments) — used as `keyterms_prompt`. Helps with proper nouns AssemblyAI keeps mis-hearing (the example file has `wianco`). Add per-run via `--keyterms "term1,term2"`.
5. **Speaker identification** via AssemblyAI's `/v1/understanding` endpoint (LLM Gateway). Tries to map diarization labels (`A`, `B`, ...) to actual names mentioned in conversation. Skipped with `--no-identify`. Pass `--speakers "Alice,Bob"` to hint candidates.
6. **Markdown output** in `recordings/` matching the project's existing style (`### <speaker>` blocks with `[start → end]` timestamps).

Cost rule of thumb (June 2026): **~$0.25/hr of audio** with everything on (U3-Pro $0.21 + diarization $0.02 + sentiment $0.02, English only).

## Repo layout

```
.
├── transcribe_assemblyai.py    # The daily driver
├── keyterms.txt                # Project-wide vocabulary nudges (loaded automatically)
├── meeting.py                  # Local mic-to-file recorder (sounddevice)
├── recordings/                 # Audio in, markdown out — gitignored
│
├── transcribe.py               # Self-host path: submit to a RunPod serverless endpoint
├── pod_run.py                  # Self-host path: spawn a one-shot RunPod pod with strict lifecycle
├── run.sh                      # Wrapper: source .env, call transcribe.py
├── server/                     # Self-host: Docker image + RunPod handler for VibeVoice-ASR
│
├── docs/                       # Topic-specific operational docs (read these before changing anything)
│   ├── assemblyai.md           # API behavior, gotchas, parameter compatibility
│   ├── runpod.md               # Image-pull lottery, lifecycle ownership, mount paths, etc.
│   └── runpod-gc/              # Stale-pod garbage collector (cron job for a separate machine)
│
└── .claude/skills/             # Slash-commands for Claude Code
    └── transcribe/SKILL.md     # /transcribe <audio> → copy + run pipeline + report path
```

## Topic-specific docs to consult before changing code

- **Speech-to-text via AssemblyAI** (`transcribe_assemblyai.py` or any audio API work): read `docs/assemblyai.md` first. AssemblyAI's API moves; the doc captures verified parameter shapes, the no-`Bearer` auth quirk, language-compatibility traps (sentiment is English-only), and the `keyterms_prompt`/`/v1/understanding` shapes. Always also fetch <https://www.assemblyai.com/docs/llms.txt> for live verification — local doc is a snapshot.
- **RunPod** (`server/`, `pod_run.py`, anything spawning pods or serverless workers): read `docs/runpod.md`. Image-pull cold-host lottery, volume mount paths (`/workspace` on pods, `/runpod-volume` on serverless), `dockerStartCmd` semantics, SSH proxy details, lifecycle ownership pattern (try/finally + atexit + signals + external GC). The RunPod path is real but has many sharp edges; the doc names them.
- **Quilton GC** (`docs/runpod-gc/`): a separate cron-driven script that runs on another machine and sweeps pods whose self-declared TTL has expired. The vlaud `pod_run.py` encodes TTL in pod names (`vlaud-<runid>-ttl<minutes>`) so the GC can clean up if a client crashes mid-run.

## Project conventions (for agents touching this code)

- **Filenames**: `YYMMDD_<basename>.{m4a,md}`. New transcriptions auto-prefix. Don't strip the prefix when working with files.
- **Output language**: always English (response, comments, identifiers, commits, docs) unless the user explicitly asks for German. Match the existing recordings' Markdown structure.
- **Lifecycle of cloud resources** (RunPod): pods MUST be deleted in `finally` + `atexit` + signal handlers, AND have a `-ttl<N>` suffix in their name so external GC can clean up if all three layers fail. Never spawn a pod without a TTL.
- **Auto-document learnings**: after non-trivial debugging on RunPod or AssemblyAI behavior, append to the relevant file under `docs/`. The docs paid off today by saving repeat re-discovery.
- **AssemblyAI**: don't pass `language_code` to streaming U3-Pro (silently ignored, use `prompt` instead). Don't use `auto_chapters`/`summarization` (deprecated). Sentiment is English-only.

## When the AssemblyAI path doesn't fit

Use the RunPod self-host path only if you specifically need:
- An offline-capable inference model (not the case for one-shot diarization)
- A model AssemblyAI doesn't have (e.g. VibeVoice's specific voice characteristics)

For everything else (German meeting recordings, diarization, speaker ID), AssemblyAI is the dependable path. The RunPod path is documented for completeness; new users should not start there.
