#!/usr/bin/env python3
"""Transcribe locally via mlx-whisper on Apple Silicon.

Usage: ./.venv/bin/python local_transcribe.py recordings/foo.m4a [--out foo.md] [--model mlx-community/whisper-large-v3-mlx]
"""

import argparse
import datetime
import pathlib
import sys
import time

import mlx_whisper


def main():
    p = argparse.ArgumentParser()
    p.add_argument("audio")
    p.add_argument("--out", default=None)
    p.add_argument("--model", default="mlx-community/whisper-large-v3-mlx")
    p.add_argument("--language", default="de", help="ISO 639-1 language code (de, en, ...) or 'auto'")
    args = p.parse_args()

    audio = pathlib.Path(args.audio).resolve()
    if not audio.exists():
        sys.exit(f"Not found: {audio}")
    out = pathlib.Path(args.out) if args.out else audio.with_suffix(".md")

    print(f"[local] model: {args.model}")
    print(f"[local] audio: {audio.name}")
    print(f"[local] (first run will download ~3GB)")

    t0 = time.time()
    kwargs = {"path_or_hf_repo": args.model, "verbose": True}
    if args.language and args.language != "auto":
        kwargs["language"] = args.language
    result = mlx_whisper.transcribe(str(audio), **kwargs)
    elapsed = time.time() - t0
    print(f"[local] done in {elapsed:.1f}s")

    stamp = datetime.datetime.now().isoformat(timespec="seconds")
    lines = [
        f"# Transcript — {audio.name}",
        "",
        f"_Transcribed locally via mlx-whisper ({args.model.split('/')[-1]}) on {stamp}_",
        f"_Detected language: {result.get('language', 'unknown')}, took {elapsed:.0f}s_",
        "",
        "## Full text",
        "",
        result["text"].strip(),
        "",
        "## Timestamped segments",
        "",
    ]
    for seg in result.get("segments", []):
        start = seg["start"]
        end = seg["end"]
        text = seg["text"].strip()
        lines.append(f"- `[{start:7.1f} → {end:7.1f}]` {text}")
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"[local] wrote {out}")


if __name__ == "__main__":
    main()
