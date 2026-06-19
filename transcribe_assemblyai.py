#!/usr/bin/env python3
"""Batch-transcribe audio files via AssemblyAI.

Per AssemblyAI's coding-agent guide (~/code/agent-docs/assemblyai/README.md):
- pre-recorded mode
- speech_models is REQUIRED → ["universal-3-pro", "universal-2"] (ordered fallback)
- speaker_labels=True (user requirement: diarization)
- language_code="de" (audio is German)

SDK handles upload + polling. One job per file, sequential (AssemblyAI's
queue handles parallelism on their side — no benefit to firing 3 transcribes
from the laptop at the same time).
"""

import argparse
import datetime
import json
import os
import pathlib
import re
import subprocess
import sys
import time
import urllib.request

import assemblyai as aai


_DATE_PREFIX_RE = re.compile(r"^\d{6}_")
_LOOSE_DATE_PREFIX_RE = re.compile(r"^(\d{6}|\d{4})[_\s]+")


def ensure_date_prefix(audio_path: pathlib.Path) -> pathlib.Path:
    """Rename audio file to YYMMDD_<basename>.<ext> based on the embedded creation_time.

    Skips files that already start with `^\\d{6}_`. Falls back to file mtime when
    the m4a doesn't carry a creation tag. Returns the (possibly new) path.
    """
    if _DATE_PREFIX_RE.match(audio_path.stem):
        return audio_path
    # try embedded tag
    try:
        out = subprocess.run(
            ["/opt/homebrew/bin/ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", str(audio_path)],
            capture_output=True, text=True, check=True,
        ).stdout
        tags = (json.loads(out).get("format") or {}).get("tags") or {}
        raw = tags.get("creation_time") or tags.get("com.apple.quicktime.creationdate")
    except Exception:
        raw = None
    if raw:
        date_str = datetime.datetime.fromisoformat(raw.replace("Z", "+00:00")).strftime("%y%m%d")
    else:
        date_str = datetime.datetime.fromtimestamp(audio_path.stat().st_mtime).strftime("%y%m%d")

    bare = _LOOSE_DATE_PREFIX_RE.sub("", audio_path.stem)
    new_path = audio_path.with_name(f"{date_str}_{bare}{audio_path.suffix}")
    if new_path == audio_path:
        return audio_path
    if new_path.exists():
        print(f"  [warn] {new_path.name} already exists — keeping {audio_path.name} as-is", file=sys.stderr)
        return audio_path
    audio_path.rename(new_path)
    print(f"  renamed {audio_path.name} -> {new_path.name}", file=sys.stderr)
    return new_path


def identify_speakers(transcript_id: str, known: list[str] | None, api_key: str) -> dict | None:
    """POST to LLM Gateway speech understanding for speaker identification.

    Returns the parsed response (expected to contain `utterances` with named speakers),
    or None on failure (logged to stderr — caller falls back to the original transcript).
    """
    body = {
        "transcript_id": transcript_id,
        "speech_understanding": {
            "request": {
                "speaker_identification": {
                    "speaker_type": "name",
                    "known_values": known or [],
                }
            }
        },
    }
    req = urllib.request.Request(
        "https://llm-gateway.assemblyai.com/v1/understanding",
        data=json.dumps(body).encode(),
        headers={"authorization": api_key, "content-type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=180) as r:
            return json.loads(r.read())
    except Exception as e:
        body = ""
        if hasattr(e, "read"):
            try:
                body = e.read().decode()[:300]
            except Exception:
                pass
        print(f"  speaker identification failed: {e} {body}", file=sys.stderr)
        return None


def _named_utterances(transcript: aai.Transcript, si_response: dict | None) -> list[dict]:
    """Merge the AssemblyAI Transcript utterances with names from the speaker-identification
    response. Returns a list of {start, end, speaker, text} dicts where `speaker` is the
    identified name when available, else the original diarization label.
    """
    orig = transcript.utterances or []
    base = [
        {"start": u.start or 0, "end": u.end or 0, "speaker": u.speaker, "text": (u.text or "").strip()}
        for u in orig
        if (u.text or "").strip()
    ]
    if not si_response:
        return base

    # The /v1/understanding response wraps the result like:
    #   { "speech_understanding": { "response": { "speaker_identification":
    #       { "mapping": {"A":"Max","B":"Elli"}, "status":"success" }}}}
    # plus a top-level "utterances" list that just echoes the original diarized output.
    # When the model can't identify names it returns mapping like {"A":"A","B":"B"} (no-op).
    mapping = (
        ((si_response.get("speech_understanding") or {}).get("response") or {})
        .get("speaker_identification") or {}
    ).get("mapping") or {}
    if mapping:
        return [{**u, "speaker": mapping.get(u["speaker"], u["speaker"])} for u in base]
    return base


def write_md(transcript: aai.Transcript, audio_name: str, out_path: pathlib.Path, si_response: dict | None = None) -> int:
    """Write a Markdown transcript matching the project's recordings/*.md style.

    Returns the number of lines written.
    """
    stamp = datetime.datetime.now().isoformat(timespec="seconds")
    lines = [f"# Transcript — {audio_name}", "", f"_Transcribed via AssemblyAI on {stamp}_", ""]

    utts = _named_utterances(transcript, si_response)
    if utts:
        speakers = sorted({u["speaker"] for u in utts if u["speaker"]})
        if speakers:
            note = " (identified)" if si_response else ""
            lines += [f"**Speakers{note}:** " + ", ".join(speakers), ""]
        current = object()
        for u in utts:
            if u["speaker"] != current:
                lines += ["", f"### {u['speaker']}"]
                current = u["speaker"]
            start_s = u["start"] / 1000
            end_s = u["end"] / 1000
            lines.append(f"- `[{start_s:7.2f} → {end_s:7.2f}]` {u['text']}")
    else:
        lines += ["## Plain transcript", "", transcript.text or "(empty)"]

    sentiments = getattr(transcript, "sentiment_analysis", None) or []
    if sentiments:
        counts = {"POSITIVE": 0, "NEUTRAL": 0, "NEGATIVE": 0}
        for s in sentiments:
            key = getattr(s, "sentiment", None)
            key = key.value if hasattr(key, "value") else str(key)
            counts[key] = counts.get(key, 0) + 1
        total = sum(counts.values()) or 1
        lines += [
            "",
            "## Sentiment",
            "",
            f"_{total} sentences analyzed — "
            f"positive {counts.get('POSITIVE',0)} ({100*counts.get('POSITIVE',0)/total:.0f}%), "
            f"neutral {counts.get('NEUTRAL',0)} ({100*counts.get('NEUTRAL',0)/total:.0f}%), "
            f"negative {counts.get('NEGATIVE',0)} ({100*counts.get('NEGATIVE',0)/total:.0f}%)_",
            "",
        ]
        for s in sentiments:
            label = getattr(s, "sentiment", None)
            label = label.value if hasattr(label, "value") else str(label)
            tag = {"POSITIVE": "🟢 POS", "NEGATIVE": "🔴 NEG", "NEUTRAL": "⚪ NEU"}.get(label, label)
            start_s = (s.start or 0) / 1000
            end_s = (s.end or 0) / 1000
            spk = getattr(s, "speaker", None)
            spk_str = f" Speaker {spk}" if spk else ""
            text = (s.text or "").strip()
            conf = getattr(s, "confidence", 0) or 0
            lines.append(f"- `[{start_s:7.2f} → {end_s:7.2f}]`{spk_str} {tag} ({conf:.2f}) — {text}")

    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return len(lines)


def transcribe_one(audio_path: pathlib.Path, out_path: pathlib.Path, config: aai.TranscriptionConfig,
                   identify: bool, known_speakers: list[str], api_key: str) -> bool:
    audio_path = ensure_date_prefix(audio_path)
    # mirror the rename onto the planned output path (out_dir/<audio_stem>.md)
    out_path = out_path.with_name(f"{audio_path.stem}.md")
    print(f"\n[{audio_path.name}] submitting...", flush=True)
    t0 = time.time()
    transcript = aai.Transcriber(config=config).transcribe(str(audio_path))

    if transcript.status == aai.TranscriptStatus.error:
        print(f"[{audio_path.name}] ERROR: {transcript.error}", file=sys.stderr)
        return False

    si_response = None
    if identify:
        print(f"[{audio_path.name}] identifying speakers (transcript_id={transcript.id})...", flush=True)
        si_response = identify_speakers(transcript.id, known_speakers, api_key)

    elapsed = time.time() - t0
    n_lines = write_md(transcript, audio_path.name, out_path, si_response)
    tag = " w/ ID" if si_response else ""
    print(f"[{audio_path.name}] done in {elapsed:.1f}s{tag}; wrote {out_path} ({n_lines} lines)", flush=True)
    return True


def main():
    p = argparse.ArgumentParser()
    p.add_argument("audio", nargs="+", help="One or more audio files")
    p.add_argument("--out-dir", default=None, help="Output directory (defaults to same as audio)")
    p.add_argument("--language", default="de", help="ISO 639-1 language code (default: de)")
    p.add_argument("--no-identify", action="store_true", help="Skip speaker identification (LLM Gateway pass)")
    p.add_argument("--speakers", default="", help="Comma-separated known speaker names to hint identification (e.g. 'Max,Elli')")
    p.add_argument("--keyterms", default="", help="Comma-separated extra terms to add to keyterms_prompt for this run only")
    p.add_argument("--keyterms-file", default=str(pathlib.Path(__file__).parent / "keyterms.txt"),
                   help="Path to a keyterms file (one term per line, # comments). Default: keyterms.txt next to this script")
    args = p.parse_args()

    api_key = os.environ.get("ASSEMBLYAI_API_KEY")
    if not api_key:
        sys.exit("Set ASSEMBLYAI_API_KEY in env")
    aai.settings.api_key = api_key

    # sentiment_analysis is English-only — API returns "models are not available in this language" for de/etc.
    enable_sentiment = args.language == "en"

    # Build keyterms list: file (if exists) + CLI extras
    keyterms: list[str] = []
    kt_file = pathlib.Path(args.keyterms_file)
    if kt_file.exists():
        for line in kt_file.read_text(encoding="utf-8").splitlines():
            t = line.strip()
            if t and not t.startswith("#"):
                keyterms.append(t)
    keyterms += [t.strip() for t in args.keyterms.split(",") if t.strip()]
    keyterms = [t for t in keyterms if len(t) <= 50][:1000]
    if keyterms:
        print(f"  using {len(keyterms)} keyterms (first: {keyterms[:5]}{'...' if len(keyterms) > 5 else ''})", file=sys.stderr)

    config = aai.TranscriptionConfig(
        speech_models=["universal-3-pro", "universal-2"],
        speaker_labels=True,
        language_code=args.language,
        sentiment_analysis=enable_sentiment,
        keyterms_prompt=keyterms or None,
    )

    audio_paths = [pathlib.Path(a).resolve() for a in args.audio]
    for a in audio_paths:
        if not a.exists():
            sys.exit(f"Not found: {a}")

    known_speakers = [s.strip() for s in args.speakers.split(",") if s.strip()]
    identify = not args.no_identify

    total_t0 = time.time()
    successes = 0
    for a in audio_paths:
        out_dir = pathlib.Path(args.out_dir) if args.out_dir else a.parent
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / f"{a.stem}.md"
        if transcribe_one(a, out_path, config, identify, known_speakers, api_key):
            successes += 1

    print(f"\nDONE: {successes}/{len(audio_paths)} succeeded in {time.time() - total_t0:.1f}s")
    if successes < len(audio_paths):
        sys.exit(1)


if __name__ == "__main__":
    main()
