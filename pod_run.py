#!/usr/bin/env python3
"""Transcribe one or more audio files via a one-shot RunPod pod.

Strict lifecycle:
- Pod is created, named with TTL suffix (`vlaud-<runid>-ttl<minutes>`)
  so the external GC on quilton can clean up if this script dies
- Pod is deleted in finally + atexit + signal handlers (SIGINT/SIGTERM/SIGHUP)
- Retries spawn up to 3× if the first host exits before container starts
- Audio + script are staged in S3 (RunPod network volume bucket),
  cleaned up at end (unless --keep-remote)
"""

import argparse
import atexit
import datetime
import json
import os
import pathlib
import signal
import sys
import time
import urllib.error
import urllib.request

import boto3
from botocore.config import Config


# --- config from env ----------------------------------------------------------

API_KEY = os.environ["RUNPOD_API_KEY"]
S3_ENDPOINT = os.environ["RUNPOD_S3_ENDPOINT"]
S3_REGION = os.environ["RUNPOD_S3_REGION"]
S3_BUCKET = os.environ["RUNPOD_S3_BUCKET"]
S3_ACCESS = os.environ["RUNPOD_S3_ACCESS_KEY_ID"]
S3_SECRET = os.environ["RUNPOD_S3_SECRET_ACCESS_KEY"]
HF_TOKEN = os.environ.get("HF_TOKEN", "")

DEFAULT_IMAGE = "mjurses/vibevoice-asr-runpod:latest"
DEFAULT_GPUS = [
    "NVIDIA RTX 6000 Ada Generation",
    "NVIDIA L40S",
    "NVIDIA L40",
    "NVIDIA RTX A6000",
    "NVIDIA A40",
    "NVIDIA H100 PCIe",
    "NVIDIA A100 80GB PCIe",
    "NVIDIA GeForce RTX 4090",
]
HEADERS = {"Authorization": f"Bearer {API_KEY}", "Content-Type": "application/json", "User-Agent": "vlaud-pod-run/1.0"}
S3 = boto3.client(
    "s3", endpoint_url=S3_ENDPOINT, region_name=S3_REGION,
    aws_access_key_id=S3_ACCESS, aws_secret_access_key=S3_SECRET,
    config=Config(signature_version="s3v4", s3={"addressing_style": "path"}, retries={"max_attempts": 5, "mode": "standard"}),
)


# --- HTTP helpers -------------------------------------------------------------

def _http(url, method="GET", body=None, timeout=30):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, headers=HEADERS, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
    return json.loads(raw) if raw else None


def rp_post(path, body):
    return _http(f"https://rest.runpod.io/v1/{path}", "POST", body)


def rp_get(path):
    return _http(f"https://rest.runpod.io/v1/{path}")


def rp_delete(path):
    try:
        _http(f"https://rest.runpod.io/v1/{path}", "DELETE")
    except Exception as e:
        print(f"  [warn] DELETE {path} failed: {e}", file=sys.stderr)


def graphql_pod(pod_id: str):
    q = (
        f'query{{ pod(input: {{ podId: "{pod_id}" }}) '
        f'{{ desiredStatus machine {{ podHostId }} runtime {{ uptimeInSeconds }} }} }}'
    )
    data = _http("https://api.runpod.io/graphql", "POST", {"query": q})
    return data["data"]["pod"]


# --- pod lifecycle ------------------------------------------------------------

def spawn_pod(name: str, env: dict, docker_cmd: list[str], gpus: list[str], disk_gb: int) -> dict:
    body = {
        "name": name,
        "imageName": DEFAULT_IMAGE,
        "gpuTypeIds": gpus,
        "gpuCount": 1,
        "containerDiskInGb": disk_gb,
        "cloudType": "SECURE",
        "env": env,
        "dockerStartCmd": docker_cmd,
    }
    return rp_post("pods", body)


def wait_running(pod_id: str, max_wait_s: int = 1200) -> str | None:
    """Block until container has uptime > 3s. Return podHostId, or None if exited."""
    deadline = time.time() + max_wait_s
    while time.time() < deadline:
        try:
            info = graphql_pod(pod_id)
        except Exception:
            time.sleep(5)
            continue
        if info.get("desiredStatus") == "EXITED":
            return None
        rt = info.get("runtime") or {}
        if rt.get("uptimeInSeconds", 0) > 3:
            return info["machine"]["podHostId"]
        time.sleep(5)
    return None


def spawn_with_retry(name_base: str, env: dict, docker_cmd: list[str], gpus: list[str], disk_gb: int, tries: int = 3) -> tuple[str, str]:
    last_err = None
    for attempt in range(1, tries + 1):
        name = f"{name_base}-try{attempt}"
        try:
            resp = spawn_pod(name, env, docker_cmd, gpus, disk_gb)
        except urllib.error.HTTPError as e:
            last_err = f"HTTP {e.code}: {e.read().decode()[:200]}"
            print(f"  [attempt {attempt}] spawn failed: {last_err}", file=sys.stderr)
            time.sleep(10)
            continue
        pod_id = resp["id"]
        gpu = (resp.get("machine") or {}).get("gpuTypeId", "?")
        dc = (resp.get("machine") or {}).get("dataCenterId", "?")
        print(f"  [attempt {attempt}] pod={pod_id} gpu={gpu} dc={dc}; waiting for container...", file=sys.stderr)
        host = wait_running(pod_id)
        if host:
            print(f"  [attempt {attempt}] container up; podHostId={host}", file=sys.stderr)
            return pod_id, host
        print(f"  [attempt {attempt}] pod {pod_id} never reached running; deleting and retrying", file=sys.stderr)
        rp_delete(f"pods/{pod_id}")
        time.sleep(10)
    raise RuntimeError(f"Could not get stable pod after {tries} attempts. last={last_err}")


# --- bootstrap (runs inside the pod) ------------------------------------------

def make_docker_cmd(job_audios_keys: list[str], job_output_keys: list[str], local_names: list[str]) -> list[str]:
    """Build a bash -c docker start command that downloads, runs batch, uploads."""
    audio_args = " ".join(f'"/root/{n}_in.m4a" "/root/{n}_out.md"' for n in local_names)
    audio_dl = "; ".join(
        f's3.download_file(B, "{k}", "/root/{n}_in.m4a")'
        for k, n in zip(job_audios_keys, local_names)
    )
    output_ul = "; ".join(
        f's3.upload_file("/root/{n}_out.md", B, "{k}")'
        for k, n in zip(job_output_keys, local_names)
    )
    script = (
        "import boto3, os, subprocess, sys, traceback\n"
        "from botocore.config import Config\n"
        "s3 = boto3.client('s3', endpoint_url=os.environ['RUNPOD_S3_ENDPOINT'], region_name=os.environ['RUNPOD_S3_REGION'], aws_access_key_id=os.environ['RUNPOD_S3_ACCESS_KEY_ID'], aws_secret_access_key=os.environ['RUNPOD_S3_SECRET_ACCESS_KEY'], config=Config(signature_version='s3v4', s3={'addressing_style':'path'}))\n"
        "B = os.environ['RUNPOD_S3_BUCKET']\n"
        "LOG_KEY = os.environ['LOG_KEY']\n"
        "def upload_log():\n"
        "    try:\n"
        "        s3.upload_file('/root/run.log', B, LOG_KEY)\n"
        "    except Exception as e:\n"
        "        print(f'log upload failed: {e}', flush=True)\n"
        "try:\n"
        "    print('downloading batch_oneshot.py + audios', flush=True)\n"
        "    s3.download_file(B, 'pod/batch_oneshot.py', '/root/batch_oneshot.py')\n"
        f"    {audio_dl}\n"
        "    print('starting batch_oneshot', flush=True)\n"
        f"    rc = subprocess.call(['python','-u','/root/batch_oneshot.py', {', '.join(repr(p) for n in local_names for p in (f'/root/{n}_in.m4a', f'/root/{n}_out.md'))}], env={{**os.environ,'PYTHONUNBUFFERED':'1'}})\n"
        "    print(f'batch rc={rc}', flush=True)\n"
        f"    {output_ul}\n"
        "    sys.exit(rc)\n"
        "except Exception:\n"
        "    traceback.print_exc()\n"
        "    sys.exit(2)\n"
        "finally:\n"
        "    upload_log()\n"
    )
    return ["bash", "-c", f"set -o pipefail; python -c {json.dumps(script)} 2>&1 | tee /root/run.log"]


# --- S3 ----------------------------------------------------------------------

def s3_upload(src: str, key: str):
    print(f"  uploading {src} -> s3://{S3_BUCKET}/{key}", file=sys.stderr)
    cfg = boto3.s3.transfer.TransferConfig(multipart_threshold=8 * 1024 * 1024, multipart_chunksize=8 * 1024 * 1024, max_concurrency=4)
    S3.upload_file(src, S3_BUCKET, key, Config=cfg)


def s3_download(key: str, dst: str):
    pathlib.Path(dst).parent.mkdir(parents=True, exist_ok=True)
    S3.download_file(S3_BUCKET, key, dst)


def s3_head(key: str):
    try:
        return S3.head_object(Bucket=S3_BUCKET, Key=key)
    except Exception:
        return None


def s3_delete_many(keys: list[str]):
    for k in keys:
        try:
            S3.delete_object(Bucket=S3_BUCKET, Key=k)
        except Exception:
            pass


# --- main ---------------------------------------------------------------------

def main():
    p = argparse.ArgumentParser()
    p.add_argument("audio", nargs="+", help="One or more audio files")
    p.add_argument("--out-dir", default="recordings")
    p.add_argument("--ttl-min", type=int, default=60, help="Pod TTL in minutes (encoded in pod name for GC)")
    p.add_argument("--disk-gb", type=int, default=40)
    p.add_argument("--keep-remote", action="store_true", help="Don't clean S3 staging after run")
    args = p.parse_args()

    audio_paths = [pathlib.Path(a).resolve() for a in args.audio]
    for a in audio_paths:
        if not a.exists():
            sys.exit(f"Not found: {a}")
    out_dir = pathlib.Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    run_id = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    short_names = [f"run{run_id}-f{i+1}" for i in range(len(audio_paths))]
    audio_keys = [f"pod-runs/{run_id}/{n}.m4a" for n in short_names]
    output_keys = [f"pod-runs/{run_id}/{n}.md" for n in short_names]
    log_key = f"pod-runs/{run_id}/run.log"
    script_key = "pod/batch_oneshot.py"

    pod_id = None
    cleanup_keys = list(audio_keys) + ([] if args.keep_remote else [log_key])

    def cleanup(reason="exit"):
        if pod_id:
            print(f"[cleanup:{reason}] deleting pod {pod_id}", file=sys.stderr)
            rp_delete(f"pods/{pod_id}")
        if cleanup_keys:
            print(f"[cleanup:{reason}] removing {len(cleanup_keys)} S3 staging keys", file=sys.stderr)
            s3_delete_many(cleanup_keys)

    atexit.register(cleanup, "atexit")
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, lambda *_: (cleanup(f"sig{sig}"), sys.exit(130)))

    try:
        # 1. ensure batch_oneshot.py is up-to-date in S3
        if pathlib.Path("server/batch_oneshot.py").exists():
            s3_upload("server/batch_oneshot.py", script_key)

        # 2. upload audios
        for src, key in zip(audio_paths, audio_keys):
            s3_upload(str(src), key)

        # 3. spawn pod with TTL-encoded name
        name_base = f"vlaud-{run_id}-ttl{args.ttl_min}"
        env = {
            "HF_TOKEN": HF_TOKEN,
            "HF_HOME": "/root/hf-cache",
            "HF_HUB_DISABLE_XET": "1",
            "RUNPOD_S3_ENDPOINT": S3_ENDPOINT,
            "RUNPOD_S3_REGION": S3_REGION,
            "RUNPOD_S3_BUCKET": S3_BUCKET,
            "RUNPOD_S3_ACCESS_KEY_ID": S3_ACCESS,
            "RUNPOD_S3_SECRET_ACCESS_KEY": S3_SECRET,
            "LOG_KEY": log_key,
        }
        docker_cmd = make_docker_cmd(audio_keys, output_keys, short_names)
        pod_id, host = spawn_with_retry(name_base, env, docker_cmd, DEFAULT_GPUS, args.disk_gb)
        print(f"[pod] running: {pod_id} ({host})", file=sys.stderr)

        # 4. poll S3 for all transcripts (or pod exits)
        ttl_deadline = time.time() + args.ttl_min * 60
        polled = 0
        while time.time() < ttl_deadline:
            polled += 1
            statuses = []
            all_ready = True
            for key in output_keys:
                h = s3_head(key)
                statuses.append(f"{key.split('/')[-1]}={'OK' if h else 'NO'}")
                if not h:
                    all_ready = False
            print(f"  [poll {polled}] {' '.join(statuses)}", file=sys.stderr)
            if all_ready:
                break
            try:
                info = graphql_pod(pod_id)
                if info.get("desiredStatus") == "EXITED" and not all_ready:
                    print(f"  [poll {polled}] pod EXITED without uploading all transcripts", file=sys.stderr)
                    break
            except Exception:
                pass
            time.sleep(30)

        # 5. download whatever transcripts exist
        downloaded = []
        for src_path, key in zip(audio_paths, output_keys):
            h = s3_head(key)
            if not h:
                print(f"  [download] {key} missing", file=sys.stderr)
                continue
            local = out_dir / f"{src_path.stem}.md"
            s3_download(key, str(local))
            print(f"  [download] {key} -> {local} ({h['ContentLength']} bytes)", file=sys.stderr)
            downloaded.append(local)

        # 6. fetch the run log (helpful for diagnosis)
        if s3_head(log_key):
            log_local = out_dir / f"{run_id}.log"
            s3_download(log_key, str(log_local))
            print(f"  [download] {log_key} -> {log_local}", file=sys.stderr)

        if not downloaded:
            sys.exit("No transcripts produced; check the run log on S3")
        print(f"\nDONE: wrote {len(downloaded)} transcript(s)")
        for d in downloaded:
            print(f"  {d}")

    finally:
        cleanup("finally")


if __name__ == "__main__":
    main()
