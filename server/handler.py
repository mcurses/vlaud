import base64
import os
import tempfile
import urllib.request

import boto3
import runpod
import torch
from botocore.config import Config
from transformers import AutoProcessor, VibeVoiceAsrForConditionalGeneration


MODEL_ID = os.environ.get("VIBEVOICE_MODEL", "microsoft/VibeVoice-ASR-HF")
DTYPE = torch.bfloat16
ATTN_IMPL = {"acoustic_tokenizer_encoder": "eager", "": "sdpa"}


print(f"Loading processor from {MODEL_ID}...")
processor = AutoProcessor.from_pretrained(MODEL_ID)

print(f"Loading model from {MODEL_ID} (attn={ATTN_IMPL}, dtype={DTYPE})...")
model = VibeVoiceAsrForConditionalGeneration.from_pretrained(
    MODEL_ID,
    dtype=DTYPE,
    device_map="auto",
    attn_implementation=ATTN_IMPL,
).eval()
print("Model ready.")


_s3_client = None


def _s3():
    global _s3_client
    if _s3_client is None:
        _s3_client = boto3.client(
            "s3",
            endpoint_url=os.environ["RUNPOD_S3_ENDPOINT"],
            region_name=os.environ["RUNPOD_S3_REGION"],
            aws_access_key_id=os.environ["RUNPOD_S3_ACCESS_KEY_ID"],
            aws_secret_access_key=os.environ["RUNPOD_S3_SECRET_ACCESS_KEY"],
            config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
        )
    return _s3_client


def _materialize_audio(job_input: dict) -> tuple[str, bool]:
    """Return (path, should_delete_after_use)."""
    if "audio_path" in job_input:
        return job_input["audio_path"], False
    fd, path = tempfile.mkstemp(suffix=".audio")
    os.close(fd)
    if "audio_s3" in job_input:
        spec = job_input["audio_s3"]
        _s3().download_file(spec["bucket"], spec["key"], path)
        return path, True
    if "audio_url" in job_input:
        urllib.request.urlretrieve(job_input["audio_url"], path)
        return path, True
    if "audio_base64" in job_input:
        with open(path, "wb") as f:
            f.write(base64.b64decode(job_input["audio_base64"]))
        return path, True
    os.remove(path)
    raise ValueError("Provide 'audio_path' (volume), 'audio_s3' (bucket+key), 'audio_url' (https), or 'audio_base64'")


def _normalize(parsed):
    out = []
    for seg in parsed or []:
        out.append({
            "start_time": seg.get("Start"),
            "end_time": seg.get("End"),
            "speaker_id": seg.get("Speaker"),
            "text": seg.get("Content", ""),
        })
    return out


def handler(job):
    job_input = job.get("input") or {}
    audio_path, should_delete = _materialize_audio(job_input)
    prompt = job_input.get("hotwords") or job_input.get("prompt")

    try:
        kwargs = {"audio": audio_path}
        if prompt:
            kwargs["prompt"] = prompt
        inputs = processor.apply_transcription_request(**kwargs).to(model.device, model.dtype)
    finally:
        if should_delete:
            try:
                os.remove(audio_path)
            except OSError:
                pass

    max_new_tokens = int(job_input.get("max_new_tokens", 32768))

    with torch.no_grad():
        output_ids = model.generate(**inputs, max_new_tokens=max_new_tokens)

    generated_ids = output_ids[:, inputs["input_ids"].shape[1]:]

    parsed = processor.decode(generated_ids, return_format="parsed")[0]
    raw = processor.decode(generated_ids, return_format="transcription_only")[0]

    return {"raw_text": raw, "segments": _normalize(parsed)}


runpod.serverless.start({"handler": handler})
