#!/usr/bin/env python3
"""
Record a meeting locally, transcribe via VibeVoice-ASR on RunPod, write Markdown.

  meeting.py record [--out meeting.wav] [--max-hours 1.0] [--device IDX]
  meeting.py transcribe --audio meeting.wav [--out meeting.md] [--audio-url URL]
"""

import argparse
import base64
import datetime
import json
import os
import pathlib
import sys
import time
import urllib.error
import urllib.request


RUNPOD_ENDPOINT_ID = os.environ.get("RUNPOD_ENDPOINT_ID")
RUNPOD_API_KEY = os.environ.get("RUNPOD_API_KEY")
SAMPLE_RATE = 24000
INLINE_LIMIT_MB = 8.0


def cmd_record(args):
    import numpy as np
    import sounddevice as sd
    import soundfile as sf

    max_seconds = int(args.max_hours * 3600)
    device = int(args.device) if args.device is not None else None

    print(f"Recording to {args.out} (max {args.max_hours:.2f}h, Ctrl+C to stop)")
    if device is not None:
        print(f"Input device: {device} ({sd.query_devices(device)['name']})")

    started = time.time()
    with sf.SoundFile(args.out, mode="w", samplerate=SAMPLE_RATE, channels=1, subtype="PCM_16") as out:
        def cb(indata, frames, time_info, status):
            if status:
                print(f"\n  warn: {status}", file=sys.stderr)
            out.write(indata.copy())

        try:
            with sd.InputStream(samplerate=SAMPLE_RATE, channels=1, callback=cb, device=device):
                while time.time() - started < max_seconds:
                    elapsed = int(time.time() - started)
                    sys.stdout.write(f"\r  {elapsed//3600:02d}:{(elapsed%3600)//60:02d}:{elapsed%60:02d}  ")
                    sys.stdout.flush()
                    time.sleep(0.5)
        except KeyboardInterrupt:
            pass

    print(f"\nSaved {int(time.time() - started)}s to {args.out}")


def _http_json(url, method="GET", body=None, headers=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    with urllib.request.urlopen(req) as resp:
        return json.loads(resp.read())


def cmd_transcribe(args):
    if not RUNPOD_ENDPOINT_ID or not RUNPOD_API_KEY:
        sys.exit("Set RUNPOD_ENDPOINT_ID and RUNPOD_API_KEY env vars")

    audio_path = pathlib.Path(args.audio)
    if not audio_path.exists():
        sys.exit(f"Not found: {audio_path}")

    if args.audio_url:
        job_input = {"audio_url": args.audio_url}
    else:
        size_mb = audio_path.stat().st_size / 1e6
        if size_mb > INLINE_LIMIT_MB:
            sys.exit(
                f"{audio_path} is {size_mb:.1f}MB (> {INLINE_LIMIT_MB:.0f}MB). "
                "Upload it to any HTTPS-reachable URL and pass --audio-url."
            )
        job_input = {"audio_base64": base64.b64encode(audio_path.read_bytes()).decode()}

    if args.max_new_tokens:
        job_input["max_new_tokens"] = args.max_new_tokens

    headers = {"Authorization": f"Bearer {RUNPOD_API_KEY}", "Content-Type": "application/json"}
    base = f"https://api.runpod.ai/v2/{RUNPOD_ENDPOINT_ID}"

    print(f"Submitting to endpoint {RUNPOD_ENDPOINT_ID}...")
    job = _http_json(f"{base}/run", method="POST", body={"input": job_input}, headers=headers)
    job_id = job["id"]
    print(f"Job: {job_id}")

    state = None
    while True:
        time.sleep(5)
        status = _http_json(f"{base}/status/{job_id}", headers=headers)
        state = status.get("status")
        sys.stdout.write(f"\r  {state}        ")
        sys.stdout.flush()
        if state in ("COMPLETED", "FAILED", "CANCELLED", "TIMED_OUT"):
            print()
            break

    if state != "COMPLETED":
        sys.exit(f"Job ended in state {state}: {json.dumps(status)[:500]}")

    _write_markdown(status["output"], args.out, audio_path.name)
    print(f"Wrote: {args.out}")


def _write_markdown(output, out_path, audio_name):
    segments = output.get("segments") or []
    raw = output.get("raw_text", "")
    stamp = datetime.datetime.now().isoformat(timespec="seconds")

    lines = [f"# Meeting transcript — {audio_name}", "", f"_Transcribed {stamp}_", ""]

    if segments:
        speakers = sorted({s.get("speaker_id") for s in segments if s.get("speaker_id") is not None})
        if speakers:
            lines += ["**Speakers:** " + ", ".join(f"{s}" for s in speakers), ""]

        current = object()
        for seg in segments:
            spk = seg.get("speaker_id")
            text = (seg.get("text") or "").strip()
            if not text:
                continue
            start = seg.get("start_time", "")
            end = seg.get("end_time", "")
            if spk != current:
                lines += ["", f"### Speaker {spk}"]
                current = spk
            lines.append(f"- `[{start} → {end}]` {text}")
    else:
        lines += ["## Raw output", "", "```", raw, "```"]

    pathlib.Path(out_path).write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)

    pr = sub.add_parser("record")
    pr.add_argument("--out", default="meeting.wav")
    pr.add_argument("--max-hours", type=float, default=1.0)
    pr.add_argument("--device", default=None, help="sounddevice input index")
    pr.set_defaults(func=cmd_record)

    pt = sub.add_parser("transcribe")
    pt.add_argument("--audio", required=True)
    pt.add_argument("--out", default="meeting.md")
    pt.add_argument("--audio-url", default=None, help="HTTPS URL if file is too large for inline upload")
    pt.add_argument("--max-new-tokens", type=int, default=None)
    pt.set_defaults(func=cmd_transcribe)

    pl = sub.add_parser("devices", help="List input devices")
    pl.set_defaults(func=lambda a: __import__("sounddevice").print_devices() if False else _list_devices())

    args = p.parse_args()
    args.func(args)


def _list_devices():
    import sounddevice as sd
    for i, d in enumerate(sd.query_devices()):
        if d["max_input_channels"] > 0:
            print(f"  [{i}] {d['name']}  (in={d['max_input_channels']}, sr={int(d['default_samplerate'])})")


if __name__ == "__main__":
    main()
