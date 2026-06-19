#!/usr/bin/env python3
"""RunPod pod GC. Deletes any pod whose name ends in `-ttlN` if its
`createdAt` + N minutes is in the past.

Pods without a `-ttlN` suffix are never touched.
"""

import argparse
import datetime
import json
import os
import re
import sys
import urllib.error
import urllib.request


TTL_RE = re.compile(r"-ttl(\d+)(?:-|$)")
ENV_FILE = "/home/max/runpod-gc/.env"


def load_api_key():
    if os.environ.get("RUNPOD_API_KEY"):
        return os.environ["RUNPOD_API_KEY"]
    if os.path.exists(ENV_FILE):
        for line in open(ENV_FILE):
            if line.startswith("RUNPOD_API_KEY="):
                return line.split("=", 1)[1].strip()
    print("RUNPOD_API_KEY not found in env or", ENV_FILE, file=sys.stderr)
    sys.exit(2)


UA = "runpod-gc/1.0 (+quilton)"


def rp_request(api_key, path, method="GET"):
    url = f"https://rest.runpod.io/v1/{path}"
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {api_key}", "User-Agent": UA}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read()
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as e:
        print(f"  HTTP {e.code} on {method} {path}: {e.read().decode()[:200]}", file=sys.stderr)
        return None


def graphql(api_key, query):
    req = urllib.request.Request(
        "https://api.runpod.io/graphql",
        data=json.dumps({"query": query}).encode(),
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json", "User-Agent": UA},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


def list_pods(api_key):
    """Return [{id, name, createdAt(ISO), desiredStatus}, ...]."""
    q = "query{ myself { pods { id name desiredStatus createdAt } } }"
    data = graphql(api_key, q)
    return data["data"]["myself"]["pods"] or []


def parse_ttl_minutes(name: str):
    m = TTL_RE.search(name or "")
    return int(m.group(1)) if m else None


def parse_iso(s: str):
    # RunPod returns "2026-05-27T15:25:00.123Z" or with tz offset
    if not s:
        return None
    try:
        if s.endswith("Z"):
            return datetime.datetime.fromisoformat(s[:-1]).replace(tzinfo=datetime.timezone.utc)
        return datetime.datetime.fromisoformat(s)
    except ValueError:
        return None


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--dry-run", action="store_true", help="Show what would be deleted, don't delete")
    args = p.parse_args()

    api_key = load_api_key()
    now = datetime.datetime.now(datetime.timezone.utc)
    stamp = now.strftime("%Y-%m-%d %H:%M:%S")
    pods = list_pods(api_key)
    print(f"[{stamp}] {len(pods)} pod(s)")

    for pod in pods:
        name = pod.get("name", "")
        pid = pod["id"]
        status = pod.get("desiredStatus", "?")
        ttl_min = parse_ttl_minutes(name)
        created = parse_iso(pod.get("createdAt"))
        if ttl_min is None or created is None:
            print(f"  SKIP    {pid} status={status} name={name!r} (no ttl marker)")
            continue
        deadline = created + datetime.timedelta(minutes=ttl_min)
        age_min = (now - created).total_seconds() / 60
        if now >= deadline:
            verb = "WOULD DELETE" if args.dry_run else "DELETE"
            print(f"  {verb} {pid} status={status} name={name!r} age={age_min:.1f}min ttl={ttl_min}min")
            if not args.dry_run:
                rp_request(api_key, f"pods/{pid}", method="DELETE")
        else:
            remaining = (deadline - now).total_seconds() / 60
            print(f"  KEEP    {pid} status={status} name={name!r} age={age_min:.1f}min ttl={ttl_min}min remaining={remaining:.1f}min")


if __name__ == "__main__":
    main()
