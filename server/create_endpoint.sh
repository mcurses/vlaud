#!/usr/bin/env bash
# Create RunPod serverless template + endpoint for vibevoice-asr.
# Prereqs: image pushed to Docker Hub, network volume created.
# Usage: source .env && ./server/create_endpoint.sh
set -euo pipefail

: "${RUNPOD_API_KEY:?Set RUNPOD_API_KEY in env}"
: "${HF_TOKEN:?Set HF_TOKEN in env}"

IMAGE="${IMAGE:-mjurses/vibevoice-asr-runpod:latest}"
VOLUME_ID="${RUNPOD_S3_BUCKET:?Set RUNPOD_S3_BUCKET (network volume id) in env}"
DATACENTER="EU-RO-1"
NAME="vlaud-vibevoice-asr"

echo "[1/2] Creating template..."
TEMPLATE_RESP=$(curl -sf -X POST \
  -H "Authorization: Bearer $RUNPOD_API_KEY" \
  -H "Content-Type: application/json" \
  https://rest.runpod.io/v1/templates \
  --data @- <<EOF
{
  "name": "$NAME",
  "imageName": "$IMAGE",
  "containerDiskInGb": 15,
  "env": {
    "HF_TOKEN": "$HF_TOKEN",
    "HF_HOME": "/runpod-volume/hf",
    "HF_HUB_ENABLE_HF_TRANSFER": "1",
    "VIBEVOICE_MODEL": "microsoft/VibeVoice-ASR-HF"
  },
  "isServerless": true
}
EOF
)
TEMPLATE_ID=$(echo "$TEMPLATE_RESP" | python3 -c "import sys,json; print(json.load(sys.stdin)['id'])")
echo "  template: $TEMPLATE_ID"

echo "[2/2] Creating endpoint..."
ENDPOINT_RESP=$(curl -sf -X POST \
  -H "Authorization: Bearer $RUNPOD_API_KEY" \
  -H "Content-Type: application/json" \
  https://rest.runpod.io/v1/endpoints \
  --data @- <<EOF
{
  "templateId": "$TEMPLATE_ID",
  "name": "$NAME",
  "networkVolumeId": "$VOLUME_ID",
  "dataCenterIds": ["$DATACENTER"],
  "gpuTypeIds": ["NVIDIA L4", "NVIDIA RTX A5000", "NVIDIA GeForce RTX 4090", "NVIDIA L40S", "NVIDIA L40"],
  "workersMin": 0,
  "workersMax": 1,
  "idleTimeout": 60,
  "scalerType": "QUEUE_DELAY",
  "scalerValue": 4,
  "flashboot": true,
  "executionTimeoutMs": 3600000
}
EOF
)
ENDPOINT_ID=$(echo "$ENDPOINT_RESP" | python3 -c "import sys,json; print(json.load(sys.stdin)['id'])")
echo "  endpoint: $ENDPOINT_ID"

echo
echo "============================================"
echo " Add this to /Users/max/code/vlaud/.env:"
echo "   RUNPOD_ENDPOINT_ID=$ENDPOINT_ID"
echo "============================================"
