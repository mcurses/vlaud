# RunPod pod GC on quilton

A small cron job that deletes RunPod pods whose self-declared TTL has expired. Backstop for clients (like `vlaud/pod_run.py`) that should clean up but might die ungracefully.

## How TTL is encoded

Pods opted into GC name themselves with the suffix `-ttl<minutes>` (e.g. `vlaud-20260527-152500-ttl60`). Clients should follow that convention.

If a pod's name doesn't contain `-ttlN`, the GC ignores it. So unrelated pods you spawn manually via the console are never touched unless you opt in by naming them.

## Files

All paths on quilton:

```
/home/max/runpod-gc/
├── gc.py                # the script
└── .env                 # RUNPOD_API_KEY (chmod 600)

/etc/cron.d/runpod-gc    # cron entry
/var/log/runpod-gc.log   # output
```

## Install (run once on quilton)

```bash
ssh quilton

mkdir -p ~/runpod-gc
# Put gc.py from this folder into ~/runpod-gc/gc.py
# (copy via scp from local code/agent-docs, OR via heredoc)

# API key in its own file, locked-down:
cat > ~/runpod-gc/.env <<'EOF'
RUNPOD_API_KEY=rpa_...
EOF
chmod 600 ~/runpod-gc/.env

# Cron entry (every 5 min). sudo because /etc/cron.d:
sudo tee /etc/cron.d/runpod-gc >/dev/null <<'EOF'
*/5 * * * * max /home/max/runpod-gc/gc.py >> /var/log/runpod-gc.log 2>&1
EOF
sudo touch /var/log/runpod-gc.log
sudo chown max:max /var/log/runpod-gc.log
```

## Sanity-check

```bash
ssh quilton 'python3 /home/max/runpod-gc/gc.py --dry-run'
# lists pods + computed action, no DELETE
ssh quilton 'tail -f /var/log/runpod-gc.log'
# watch cron output
```

## Verification

After installing, spawn a test pod from your laptop:

```bash
curl -s -X POST -H "Authorization: Bearer $RUNPOD_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"name":"gctest-ttl1","imageName":"alpine:latest","gpuTypeIds":["NVIDIA RTX A5000"],"gpuCount":1,"containerDiskInGb":5,"cloudType":"COMMUNITY","dockerStartCmd":["sleep","3600"]}' \
  https://rest.runpod.io/v1/pods
```

Within ~5 min of its creation timestamp + 1 minute TTL, `gc.py` should delete it. Check `/var/log/runpod-gc.log`.

## Failure modes

- **No API key** → script exits non-zero with a clear message. cron mailing or `journalctl -u cron` surfaces it.
- **API outage** → script gives up after `urlopen` timeout; next cron run retries. No state is kept locally.
- **Pod name parsing edge cases** → unknown / unparseable names are skipped (logged as `SKIP`). Never deletes a pod with no TTL marker.
- **Cron stops running** → silent failure. Add a separate health-check (heartbeat ping to a monitor of your choice) if you want to detect this.

## Why this exists

`vlaud/pod_run.py` already does `try/finally` + signal handlers to delete its pod. But:
- If the laptop loses power mid-run, the `finally` never executes.
- If a hook or wrapper SIGKILLs the script, signal handlers don't fire.
- Future agents may forget to use the wrapper at all and spawn pods directly.

GC is the belt to that suspenders. Worst case the pod runs an extra ~5 min beyond its TTL — bounded.

## Updating

If you change `gc.py`, scp the new version to quilton:

```bash
scp gc.py quilton:~/runpod-gc/gc.py
```

Cron picks up the next run automatically.
