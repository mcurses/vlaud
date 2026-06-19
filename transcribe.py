#!/usr/bin/env python3
"""
One-shot: upload an audio file to RunPod S3, then transcribe via the
RunPod serverless endpoint and write Markdown.

Usage:
  ./.venv/bin/python transcribe.py path/to/audio.m4a [--out meeting.md] [--keep-remote]

Env vars (load via `set -a; source .env; set +a` before running):
  RUNPOD_ENDPOINT_ID, RUNPOD_API_KEY
  RUNPOD_S3_ENDPOINT, RUNPOD_S3_REGION, RUNPOD_S3_BUCKET,
  RUNPOD_S3_ACCESS_KEY_ID, RUNPOD_S3_SECRET_ACCESS_KEY
"""

import argparse
import datetime
import json
import os
import pathlib
import sys
import time
import urllib.request
import uuid

import boto3
from botocore.config import Config


REQUIRED = [
    "RUNPOD_ENDPOINT_ID", "RUNPOD_API_KEY",
    "RUNPOD_S3_ENDPOINT", "RUNPOD_S3_REGION", "RUNPOD_S3_BUCKET",
    "RUNPOD_S3_ACCESS_KEY_ID", "RUNPOD_S3_SECRET_ACCESS_KEY",
]


def _check_env():
    missing = [k for k in REQUIRED if not os.environ.get(k)]
    if missing:
        sys.exit(f"Missing env vars: {', '.join(missing)}\nDid you `set -a; source .env; set +a`?")


def _s3_client():
    return boto3.client(
        "s3",
        endpoint_url=os.environ["RUNPOD_S3_ENDPOINT"],
        region_name=os.environ["RUNPOD_S3_REGION"],
        aws_access_key_id=os.environ["RUNPOD_S3_ACCESS_KEY_ID"],
        aws_secret_access_key=os.environ["RUNPOD_S3_SECRET_ACCESS_KEY"],
        config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
    )


def _upload(path: pathlib.Path) -> tuple[str, str]:
    bucket = os.environ["RUNPOD_S3_BUCKET"]
    key = f"transcribe-staging/{datetime.datetime.now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}-{path.name}"
    size_mb = path.stat().st_size / 1e6

    s3 = _s3_client()
    print(f"Uploading {path.name} ({size_mb:.1f} MB) -> s3://{bucket}/{key}")
    started = time.time()
    last = [started, 0]

    def progress(bytes_done):
        last[1] += bytes_done
        now = time.time()
        if now - last[0] > 1.0:
            pct = 100 * last[1] / (size_mb * 1e6)
            sys.stdout.write(f"\r  {pct:5.1f}%  ({last[1]/1e6:.1f}/{size_mb:.1f} MB)")
            sys.stdout.flush()
            last[0] = now

    s3.upload_file(str(path), bucket, key, Callback=progress)
    print(f"\n  done in {time.time() - started:.1f}s")

    presigned = s3.generate_presigned_url(
        "get_object",
        Params={"Bucket": bucket, "Key": key},
        ExpiresIn=6 * 3600,
    )
    return key, presigned


def _delete(key: str):
    try:
        _s3_client().delete_object(Bucket=os.environ["RUNPOD_S3_BUCKET"], Key=key)
        print(f"Removed s3://{os.environ['RUNPOD_S3_BUCKET']}/{key}")
    except Exception as e:
        print(f"  warn: cleanup failed ({e})", file=sys.stderr)


def _http_json(url, method="GET", body=None, headers=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    with urllib.request.urlopen(req) as resp:
        return json.loads(resp.read())


def _transcribe_s3(bucket: str, key: str, max_new_tokens: int | None, hotwords: str | None):
    endpoint = os.environ["RUNPOD_ENDPOINT_ID"]
    api_key = os.environ["RUNPOD_API_KEY"]
    job_input: dict = {"audio_s3": {"bucket": bucket, "key": key}}
    if max_new_tokens:
        job_input["max_new_tokens"] = max_new_tokens
    if hotwords:
        job_input["hotwords"] = hotwords

    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    base = f"https://api.runpod.ai/v2/{endpoint}"

    print(f"Submitting to endpoint {endpoint}...")
    job = _http_json(f"{base}/run", method="POST", body={"input": job_input}, headers=headers)
    job_id = job["id"]
    print(f"Job: {job_id}")

    started = time.time()
    last_state = None
    while True:
        time.sleep(5)
        status = _http_json(f"{base}/status/{job_id}", headers=headers)
        state = status.get("status")
        elapsed = int(time.time() - started)
        sys.stdout.write(f"\r  {state:<12}  {elapsed//60:02d}:{elapsed%60:02d}      ")
        sys.stdout.flush()
        last_state = state
        if state in ("COMPLETED", "FAILED", "CANCELLED", "TIMED_OUT"):
            print()
            break

    if last_state != "COMPLETED":
        sys.exit(f"Job ended in state {last_state}: {json.dumps(status)[:1000]}")

    return status["output"]


def _write_markdown(output, out_path, audio_name):
    segments = output.get("segments") or []
    raw = output.get("raw_text", "")
    stamp = datetime.datetime.now().isoformat(timespec="seconds")
    lines = [f"# Meeting transcript — {audio_name}", "", f"_Transcribed {stamp}_", ""]
    if segments:
        speakers = sorted({s.get("speaker_id") for s in segments if s.get("speaker_id") is not None})
        if speakers:
            lines += ["**Speakers:** " + ", ".join(str(s) for s in speakers), ""]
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
    p.add_argument("audio", help="Path to audio file (.m4a/.mp3/.wav/.flac/...)")
    p.add_argument("--out", default=None, help="Output markdown (default: <audio>.md)")
    p.add_argument("--keep-remote", action="store_true", help="Don't delete the S3 object after transcribe")
    p.add_argument("--max-new-tokens", type=int, default=None)
    p.add_argument("--hotwords", default=None, help="Comma-separated hint words / names")
    args = p.parse_args()

    _check_env()

    audio_path = pathlib.Path(args.audio).expanduser().resolve()
    if not audio_path.exists():
        sys.exit(f"Not found: {audio_path}")

    out_path = pathlib.Path(args.out) if args.out else audio_path.with_suffix(".md")

    s3_key, _ = _upload(audio_path)
    try:
        output = _transcribe_s3(os.environ["RUNPOD_S3_BUCKET"], s3_key, args.max_new_tokens, args.hotwords)
        _write_markdown(output, out_path, audio_path.name)
        print(f"Wrote: {out_path}")
    finally:
        if not args.keep_remote:
            _delete(s3_key)


if __name__ == "__main__":
    main()
