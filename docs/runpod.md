# RunPod — learnings

Hard-won knowledge from working with pods + serverless + network volumes. The official docs cover the happy path; this file is the gap.

Cross-references for project-specific deployed state:
- `~/code/codex-spaces/vn-pipeline/agent-docs/RUNPOD_INFRASTRUCTURE.md` — comfyui endpoints, cold-start measurements
- `~/code/codex-spaces/vn-pipeline/agent-docs/epics/008-runpod-cloud-rendering/NOTES.md` — early lessons from setting up serverless

---

## Pods: volume mount path is NOT `/runpod-volume`

**Network volumes on pods mount at the path specified by the template's `volumeMountPath` field. The default is `/workspace`, not `/runpod-volume`.**

**Why:** I assumed `/runpod-volume` was universal because that's the convention for serverless workers. Pods use a different mount point. Spent over an hour debugging "container is not running" crashes that were really just `python /runpod-volume/pod/oneshot.py` failing on a non-existent path.

How to verify on a running pod:

```bash
ssh <podHostId>@ssh.runpod.io 'mount | grep runpod'
# expect: mfs#euro.runpod.net:9421 on /workspace type fuse (rw,...)
```

How to find the configured mount path without SSH:

```bash
# REST: GET /v1/pods/{podId} returns volumeMountPath
curl -s -H "Authorization: Bearer $RUNPOD_API_KEY" \
  https://rest.runpod.io/v1/pods/$POD_ID | jq .volumeMountPath
```

Default in API: `/workspace`. Override via `volumeMountPath` field in the template (not the pod create call directly).

---

## Pods: SSH access is `<podId>-<hash>@ssh.runpod.io`

**The SSH username for secure-cloud pods is `<podId>-<hash>`, where `<hash>` is the 8-char `machine.podHostId` suffix from GraphQL — not just the pod id.**

**Why:** `ssh <podId>@ssh.runpod.io` returns `Permission denied (publickey)` even with the correct account key, because the proxy doesn't recognise the bare pod id as a route. The full `podHostId` is `<podId>-<hostHash>`.

Get the full host id:

```bash
curl -s -X POST -H "Authorization: Bearer $RUNPOD_API_KEY" \
  -H "Content-Type: application/json" \
  -d "{\"query\":\"query{ pod(input: { podId: \\\"$POD_ID\\\" }) { machine { podHostId } } }\"}" \
  https://api.runpod.io/graphql | jq -r '.data.pod.machine.podHostId'
# -> e.g. fhue6108aojaea-64410ea2
```

Then:

```bash
ssh fhue6108aojaea-64410ea2@ssh.runpod.io 'command'
```

### macOS quirk: SSH requires a real PTY

The RunPod SSH proxy refuses non-PTY sessions with `Your SSH client doesn't support PTY`, but `-tt` from a non-terminal stdin (Bash tool, piped input) doesn't always allocate one either.

Workaround on macOS: wrap with `script(1)`:

```bash
echo 'remote_command_here; exit' | \
  script -q /dev/null ssh -tt -o BatchMode=yes \
    -o StrictHostKeyChecking=no \
    <podHostId>@ssh.runpod.io
```

`script -q /dev/null` allocates a real PTY around the SSH process. Pipe the remote commands via stdin and end with `exit` so the session closes cleanly.

### Account key matters

The proxy authenticates against keys registered at `Settings → SSH Keys` in the dashboard, also visible via:

```bash
curl -s -X POST -H "Authorization: Bearer $RUNPOD_API_KEY" \
  -d '{"query":"query{ myself { pubKey } }"}' \
  https://api.runpod.io/graphql
```

The `PUBLIC_KEY` env var on the pod is for inside-container sshd (which needs to be started by the container's entrypoint). Overriding `dockerStartCmd` typically skips the entrypoint that wires PUBLIC_KEY to `/root/.ssh/authorized_keys`, so an in-container sshd will reject your key. The proxy SSH still works because it terminates on the host, not in the container.

---

## Pods: `dockerStartCmd` is an array, not a string

The REST API field that overrides the container CMD is `dockerStartCmd`, and it must be an **array of strings**:

```json
{
  "dockerStartCmd": ["python", "-u", "/workspace/pod/oneshot.py", "/workspace/pod/audio.m4a", "/workspace/pod/out.md"]
}
```

Common mistakes:
- `"dockerArgs": "..."` — that's the GraphQL `saveTemplate` field, **rejected by REST** with `key provided in request body which is not in input schema: 'dockerArgs'`.
- `"dockerStartCmd": "python -u ..."` (string) — invalid, must be array.

To run a shell pipeline / multiple commands:

```json
"dockerStartCmd": ["bash", "-c", "cmd1 && cmd2 || cmd3"]
```

Note: a `dockerStartCmd` that exits immediately leaves the container in `not running` state. The pod stays rented (and billed) until you `DELETE /v1/pods/{id}`.

---

## Pods: container disk sizing

`containerDiskInGb: 25` is the minimum for an image ~15GB extracted. With ~20GB the pod tends to crash at boot. Bump to 50GB if the runtime also writes large temp files into container storage (rather than the network volume).

Models cached on `/workspace` (the volume) don't count against container disk.

---

## Serverless: `throttled: 1` is not necessarily a GPU shortage

`workers.throttled: 1` in the `/health` endpoint commonly means:
- Worker placement still in progress (RunPod looking for a host)
- Image pull underway on a fresh host (can be **~22 min for a 25GB image** per vn-pipeline measurements)

It does NOT mean "no GPU available" automatically. The dashboard "High Supply" badge is a separate signal and can coexist with `throttled: 1` during cold start. Wait at least 10-20 minutes for fresh-host pulls before assuming capacity is gone.

`workers.unhealthy: 1` is the real failure signal — container started, the inner `start.sh` exited non-zero. Diagnose by adding logs to the volume.

---

## Serverless: `workersStandby: 1` is not a billed always-on worker

For an endpoint with `workersMin: 0, workersStandby: 1`, the standby slot is a *warm cache* (image, model state) and is NOT billed while idle.

Verified by querying `myself.currentSpendPerHr` while two endpoints had `workersStandby: 1` with no jobs running: spend was $0/hr (excluding a separate active pod).

The vn-pipeline NOTES.md predates this behavior or referred to `workersMin > 0`. **Verify by checking `currentSpendPerHr` before/after creating an endpoint.**

```bash
curl -s -X POST -H "Authorization: Bearer $RUNPOD_API_KEY" \
  -d '{"query":"query{ myself { currentSpendPerHr clientBalance } }"}' \
  https://api.runpod.io/graphql
```

---

## Serverless: network volume forces single-DC scheduling

Attaching a network volume to a serverless endpoint pins all workers to the volume's datacenter. If that DC has low GPU supply for your `gpuTypeIds`, you'll sit in `IN_QUEUE` indefinitely with workers stuck at 0 (or `throttled: 1`).

Mitigations:
- Don't attach the volume if the model can be baked into the image (≥25GB image is fine).
- Bake the model in for big artefacts; use the volume only for transient I/O (audio staging, output drops).
- If you do pin to a DC, choose one with the broadest `gpuTypeIds` overlap (EU-RO-1 and US-KS-2 are usually strong).

---

## Storage: a network volume IS its S3 bucket

The volume id is the S3 bucket name. The S3 endpoint URL depends on the datacenter:

```
https://s3api-<dc-id-lowercase>.runpod.io
```

e.g. for a volume in `EU-RO-1`: `https://s3api-eu-ro-1.runpod.io`.

Credentials are separate from the account API key; generate via `Settings → S3 API Keys`. boto3 setup:

```python
s3 = boto3.client('s3',
    endpoint_url='https://s3api-eu-ro-1.runpod.io',
    region_name='eu-ro-1',
    aws_access_key_id=...,
    aws_secret_access_key=...,
    config=Config(signature_version='s3v4', s3={'addressing_style': 'path'}),
)
```

Files written to the volume from inside a pod (e.g. `/workspace/foo.txt`) are visible via `s3.head_object(Bucket=<volume-id>, Key='foo.txt')` in near real-time — useful for polling job state from a laptop without SSH.

---

## Storage: presigned URLs DON'T work against RunPod's S3

RunPod's S3 implementation requires the SigV4 signature in the `Authorization` HTTP header. **It does not accept signatures in query parameters** (the standard AWS presigned-URL format).

Symptom: presigned GET returns `401 missing Authorization header` or `403 AccessDenied`.

Workaround: don't try to share read access via presigned URLs. From a pod that needs to fetch volume files cross-DC, either:
1. Attach the volume to the pod (fuse mount, instant access)
2. Pass the S3 keys as env vars and use boto3 in the pod
3. Use a different storage provider (R2, B2, S3) for sharing URLs

---

## Long-audio inference OOMs with `attn_implementation="eager"` (use per-submodule dict)

For models that mix a small audio encoder (which doesn't support sdpa) and a large language-model decoder (which does), setting `attn_implementation="eager"` globally OOMs the LM on long sequences (the attention matrix is quadratic in seq length, and softmax materializes it in fp32).

**Concrete example, VibeVoice-ASR-HF on 30-min audio:**

- `attn_implementation="sdpa"` → fails immediately with `VibeVoiceAcousticTokenizerEncoderModel does not support an attention implementation through torch.nn.functional.scaled_dot_product_attention`
- `attn_implementation="eager"` → loads fine but OOMs in Qwen2 decoder during `model.generate`. RTX 4090 (24GB) needs 9.4 GiB single allocation, L40S (48GB) needs 18.8 GiB. Both fail.
- **Fix: per-submodule dict.** transformers 5.x accepts:

  ```python
  model = SomeModel.from_pretrained(
      MODEL_ID,
      dtype=torch.bfloat16,
      device_map="auto",
      attn_implementation={"acoustic_tokenizer_encoder": "eager", "": "sdpa"},
  )
  ```

  Key `""` = default for any submodule not listed.

**General rule:** if the model wraps multiple components with different attn capabilities, don't blanket-set `attn_implementation`. Use the dict form, or check the model's docs for which submodules need which backend.

**flash_attention_2** is even better for long sequences (no quadratic memory) but requires `pip install flash-attn --no-build-isolation` (~10min compile) and a GPU with compute capability ≥7.5. Try sdpa first; fall back to flash_attention_2 only if sdpa still OOMs.

---

## Pods exit silently when account balance is low

Symptom: pod was created successfully, container started, ran for some time, then `desiredStatus` flips to `EXITED` with `lastStatusChange: "Exited by Runpod: ..."` and `runtime: null`. SSH into the host returns `container not found`.

This isn't a host eviction — it's RunPod's billing safeguard. When `myself.clientBalance` drops near zero, running pods are killed without explicit warning in the pod API. Always check before spawning a long-running pod:

```bash
curl -s -X POST -H "Authorization: Bearer $RUNPOD_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"query":"query{ myself { clientBalance currentSpendPerHr } }"}' \
  https://api.runpod.io/graphql
```

Rule of thumb: a 30-minute transcription job on a $0.69/hr pod needs at least $0.50 in headroom. If `clientBalance` is under $1 and you're about to start a long pod, top up first.

(Distinct from the "exited before container ever started" pattern: that one has `runtime: null` AND no `lastStatusChange` indicating Runpod-side action — that's a transient host scheduling failure, retry with a different host.)

---

## SSH via `script -q /dev/null ssh -tt` echoes commands — watch your greps

RunPod's SSH proxy requires a PTY. From a non-tty stdin (Bash tool, scripts) on macOS, the trick is to wrap with `script(1)`:

```bash
echo 'remote_cmd; exit' | script -q /dev/null ssh -tt user@ssh.runpod.io
```

**Trap:** the PTY echoes back each command line you send. If you `echo STATUS=ended` remotely, the local SSH session output contains BOTH the echoed input line `echo STATUS=ended` AND the actual output `STATUS=ended`. A naive `grep STATUS=ended` on that output matches both — including the input echo, giving a false-positive on the first poll.

Mitigations:
- Don't put your sentinel words inside the echo'd shell command. Use a runtime-computed nonce: `SENTINEL=$RANDOM; echo "BEGIN-$SENTINEL"; ...; echo "END-$SENTINEL"`. The echoed command has the literal `$SENTINEL`, the output has the digits.
- Or skip SSH-based monitoring entirely when you have an alternative signal (S3 head_object, log files synced via volume). Pure-S3 polling has no echo-trap.
- `scp` over the RunPod proxy fails (`subsystem request failed`) for SFTP and `-O` legacy mode too; use `tar -czf - … | script -q /dev/null ssh -tt host 'tar -xzf -'` for files, but **only text/tar streams** — binary stdin through `script` corrupts (script renders binary as terminal-control chars).

---

## Image base: `runpod/pytorch:2.4.0` ships torch 2.4 — incompatible with transformers 5.x

The runpod/pytorch:2.4.0-py3.11-cuda12.4.1-devel-ubuntu22.04 base has PyTorch 2.4.1. `transformers>=5.0` requires `torch.distributed.tensor.device_mesh` which was added in PyTorch 2.5.

Symptom at handler boot:

```
ModuleNotFoundError: No module named 'torch.distributed.tensor.device_mesh'
```

Fixes:
- Use a newer base (`runpod/pytorch:2.6.0-...` or `2.7.0-...`)
- Or pin transformers <5 if your model class is available there
- Or `pip install --upgrade torch torchvision torchaudio --index-url https://download.pytorch.org/whl/cu124` in the Dockerfile (quick fix; pulls ~3GB more)

---

## Image pull on cold hosts is unpredictable (the lottery)

Same image, same registry, two different worker hosts → wildly different pull times. Measured: `mjurses/vibevoice-asr-runpod:latest` (~14GB extracted, runpod/pytorch:2.8 base + boto3/transformers/etc) pulled in **<30s on a host that had the base cached** vs **>30 min on cold hosts** that had to pull `runpod/pytorch:2.8.0-py3.11-cuda12.8.1-cudnn-devel-ubuntu22.04` from scratch.

We don't get to control which host RunPod picks. Practical implications:

- `wait_running` polling for `uptimeInSeconds > 0` needs a generous budget. **At least 1200s (20 min). Better: 2400s (40 min).** Below that you'll false-negative on slow pulls and waste retries.
- Even with 20-min waits, 3-in-a-row failures are common today (the "good hosts" are scarce or already loaded by other tenants).
- A small alpine pod (a few MB) booted in **32s on US-TX-3** during the same minutes our 14GB image was stuck at uptime=0 elsewhere. RunPod itself was healthy; the bottleneck was their image-distribution layer.

Mitigations, in order of effort:

1. **Use a smaller base**. `cuda12.8.1-cudnn-devel` is ~10GB. The `runtime` variants are ~3-4GB. devel is only needed at build time; for inference, `cuda12.8.1-cudnn-runtime` is enough.
2. **Pre-pull via templates** (RunPod Pod Templates). Less reliable than expected — templates pre-warm SOME hosts, not all.
3. **Push image to a CDN-backed registry** (GHCR, ECR Public). Docker Hub specifically can throttle, especially when many tenants pull the same large image.
4. **Use serverless** — `workersStandby: 1` keeps the image cached on a host between calls. First call cold-starts; subsequent calls reuse the cached snapshot.

For one-off pods, the cheapest hardening is just bumping `max_wait_s` to 2400 and adding a 5-attempt retry, then accepting that worst-case ~3h of wall-clock per spawn is possible.

---

## Pod lifecycle ownership — `try/finally` is necessary but not sufficient

A pod created via `POST /v1/pods` is billed continuously until `DELETE /v1/pods/{id}` — even if the container CMD has exited, even if the host hasn't pulled the image yet, even if the network volume mount failed. Ad-hoc "create then forget" patterns are how today's $6 of debug spend happened.

The pattern I now use (see `vlaud/pod_run.py`):

```python
pod_id = None
def cleanup():
    if pod_id:
        rp_delete(f"pods/{pod_id}")
    # also: S3 staging keys

# 1. process-end guard (normal exit, including unhandled exceptions)
atexit.register(cleanup)
# 2. signal-end guard (SIGINT, SIGTERM, SIGHUP)
for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
    signal.signal(sig, lambda *_: (cleanup(), sys.exit(130)))
# 3. try-block guard (in-script success/failure)
try:
    pod_id = spawn_with_retry(...)
    do_work(pod_id)
finally:
    cleanup()
```

`atexit` + `try/finally` cover normal exit and most exceptions. Signal handlers cover Ctrl-C and `kill`. **All three are necessary** because:
- Without `atexit`: `sys.exit()` inside a deep function bypasses the outer `finally`.
- Without `try/finally`: an exception during cleanup itself can short-circuit atexit (atexit handlers don't re-raise).
- Without signal handlers: SIGTERM (e.g. macOS Activity Monitor "Force Quit") doesn't trigger atexit or finally.

**Even all three can be defeated by**:
- SIGKILL (impossible to handle, by design)
- Laptop power loss
- A wrapper that wraps your wrapper and kills the inner

So the real belt-and-suspenders is **a separate GC process** that doesn't share fate with the client. Encode the TTL in the pod's name (`vlaud-jobname-ttl60`) and let a cron-driven `gc.py` on a different machine sweep stale pods. See `~/code/codex-spaces/home/quilton/runpod-gc.md` for the actual deployment.

---

## TTL-encoded pod names for external GC

When spawning pods that should auto-clean if the client crashes, name them with a `-ttl<minutes>` suffix:

```
vlaud-20260527-152500-ttl60        # delete 60 min after createdAt
vlaud-20260527-152500-ttl60-try1   # retry-attempt suffix is fine, GC regex matches
```

GC parses the integer between `-ttl` and the next `-` (or end), compares `createdAt + N minutes` to now, deletes if past. Pods without `-ttl` are never touched.

Reference impl: `~/code/codex-spaces/home/quilton/gc.py` (~50 lines stdlib-only Python, cron'd every 5 min).

---

## urllib gets 403 from `api.runpod.io`; curl from the same machine gets 200

Symptom: `urllib.error.HTTPError: HTTP Error 403: Forbidden` against `https://api.runpod.io/graphql` from Python, while `curl -H "Authorization: Bearer $RUNPOD_API_KEY" https://api.runpod.io/graphql ...` returns 200 with the same key.

Root cause: RunPod blocks the default `User-Agent: Python-urllib/3.X`. Setting any other UA fixes it.

Fix in every urllib call to runpod.io:

```python
headers = {"Authorization": f"Bearer {API_KEY}", "Content-Type": "application/json", "User-Agent": "myproject/1.0"}
```

Applies to both `api.runpod.io/graphql` and `rest.runpod.io/v1/*`. boto3 to `s3api-*.runpod.io` does not have this problem (sends its own UA).

---

## zsh on macOS treats `$status` as read-only

Trivial but I tripped on it twice today writing Monitor scripts:

```bash
state=$(curl ...)
status=$(echo "$state" | jq -r .status)   # zsh: read-only variable: status
```

Pick a different variable name (`st`, `state_str`, anything). Bash doesn't have this; only zsh.

---

## `tail -F $(ls -t | head -1)` picks the wrong file from monitor loops

When using `Monitor` and tailing a "latest output file" determined at monitor start, the monitor's OWN output file is often the most recently created — leading to either self-recursion or accidentally tailing an unrelated earlier task's output.

Always pass the explicit file path:

```bash
# bad: monitor may pick its own output, or a previous task's
tail -F "$(ls -t /tmp/tasks/ | head -1)"

# good: pin to the specific task you care about
tail -F /tmp/tasks/<actual-task-id>.output
```

---

## Debugging cheatsheet (commands I actually used)

```bash
source .env  # has RUNPOD_API_KEY, S3 creds, etc.

# All endpoints
curl -s -H "Authorization: Bearer $RUNPOD_API_KEY" https://rest.runpod.io/v1/endpoints | jq

# Endpoint health (worker counts, queue, fail counts)
curl -s -H "Authorization: Bearer $RUNPOD_API_KEY" https://api.runpod.ai/v2/$EP_ID/health

# Templates (volumeMountPath, env vars, containerDiskInGb)
curl -s -H "Authorization: Bearer $RUNPOD_API_KEY" \
  https://rest.runpod.io/v1/templates/$TPL_ID

# Network volumes
curl -s -H "Authorization: Bearer $RUNPOD_API_KEY" \
  -X POST -H "Content-Type: application/json" \
  -d '{"query":"query{ myself { networkVolumes { id name dataCenterId size } } }"}' \
  https://api.runpod.io/graphql

# Current hourly spend (truth source for billing)
curl -s -H "Authorization: Bearer $RUNPOD_API_KEY" \
  -X POST -H "Content-Type: application/json" \
  -d '{"query":"query{ myself { currentSpendPerHr clientBalance spendLimit } }"}' \
  https://api.runpod.io/graphql

# Pod runtime (uptime, GPU util) — uptime=0 means container not up yet
curl -s -H "Authorization: Bearer $RUNPOD_API_KEY" \
  -X POST -H "Content-Type: application/json" \
  -d "{\"query\":\"query{ pod(input: { podId: \\\"$POD_ID\\\" }) { desiredStatus runtime { uptimeInSeconds gpus { gpuUtilPercent } } machine { podHostId } } }\"}" \
  https://api.runpod.io/graphql

# Pod's SSH user (podHostId)
# -> use the value above with ssh <podHostId>@ssh.runpod.io
```

REST vs GraphQL split (annoying but real):
- Endpoints CRUD: REST `rest.runpod.io/v1/endpoints`
- Templates CRUD: GraphQL `saveTemplate` is older but still works; REST `rest.runpod.io/v1/templates` is newer
- Job submission/status: REST `api.runpod.ai/v2/{endpoint}/run|status|cancel`
- Account billing, GPU types catalog: GraphQL `api.runpod.io/graphql`

Note the three different base hosts: `rest.runpod.io`, `api.runpod.ai`, `api.runpod.io`. Don't mix them up.

---

## Bake-in vs volume vs download — the trilemma

| Approach | Image size | Fresh-host cold start | Cached-host cold start | Risk |
|---|---|---|---|---|
| **A. Bake models in image** | huge (15-25GB) | up to 22 min | ~3 min | Image pull dominates first time |
| **B. Download to container disk at boot** | small (~2GB) | 3-5 min | 3-5 min | Every fresh worker re-downloads |
| **C. Network volume mount** | small (~2GB) | ~30-60s | ~30-60s | Pinned to one DC; mount has been historically unreliable on serverless workers |

Default to **A** for >5GB models (one-time pull amortises). **C** is theoretically optimal but historically flaky on serverless (volumeMountPath confusion, mount race conditions); use it for *transient* data only, not the model cache.

See `~/code/codex-spaces/vn-pipeline/agent-docs/RUNPOD_INFRASTRUCTURE.md` for measured numbers on real workloads.
