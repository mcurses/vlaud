#!/usr/bin/env python3
"""One-shot transcription: load model, transcribe audio file, write markdown. Exit.

Usage: oneshot.py <audio_path> <output_md_path>
"""

import datetime
import os
import pathlib
import sys
import time

import torch
from transformers import AutoProcessor, VibeVoiceAsrForConditionalGeneration


MODEL_ID = os.environ.get("VIBEVOICE_MODEL", "microsoft/VibeVoice-ASR-HF")
MAX_NEW_TOKENS = int(os.environ.get("VIBEVOICE_MAX_NEW_TOKENS", "65536"))


def main():
    audio_path = sys.argv[1]
    output_path = sys.argv[2]

    print(f"[oneshot] CUDA available: {torch.cuda.is_available()}, devices: {torch.cuda.device_count()}", flush=True)
    if torch.cuda.is_available():
        print(f"[oneshot] GPU: {torch.cuda.get_device_name(0)}", flush=True)

    t0 = time.time()
    print(f"[oneshot] loading processor from {MODEL_ID}...", flush=True)
    processor = AutoProcessor.from_pretrained(MODEL_ID)

    print(f"[oneshot] loading model from {MODEL_ID}...", flush=True)
    model = VibeVoiceAsrForConditionalGeneration.from_pretrained(
        MODEL_ID,
        dtype=torch.bfloat16,
        device_map="auto",
        attn_implementation={"acoustic_tokenizer_encoder": "eager", "": "sdpa"},
    ).eval()
    print(f"[oneshot] model loaded in {time.time() - t0:.1f}s", flush=True)

    print(f"[oneshot] preprocessing {audio_path}...", flush=True)
    t1 = time.time()
    inputs = processor.apply_transcription_request(audio=audio_path).to(model.device, model.dtype)
    print(f"[oneshot] preprocessing done in {time.time() - t1:.1f}s", flush=True)

    print(f"[oneshot] generating (max_new_tokens={MAX_NEW_TOKENS})...", flush=True)
    t2 = time.time()
    with torch.no_grad():
        output_ids = model.generate(**inputs, max_new_tokens=MAX_NEW_TOKENS)
    print(f"[oneshot] generation done in {time.time() - t2:.1f}s", flush=True)

    generated_ids = output_ids[:, inputs["input_ids"].shape[1]:]
    parsed = processor.decode(generated_ids, return_format="parsed")[0]
    raw = processor.decode(generated_ids, return_format="transcription_only")[0]

    audio_name = pathlib.Path(audio_path).name
    stamp = datetime.datetime.now().isoformat(timespec="seconds")
    lines = [f"# Meeting transcript — {audio_name}", "", f"_Transcribed {stamp}_", ""]

    if parsed:
        speakers = sorted({s.get("Speaker") for s in parsed if s.get("Speaker") is not None})
        if speakers:
            lines += ["**Speakers:** " + ", ".join(str(s) for s in speakers), ""]
        current = object()
        for seg in parsed:
            spk = seg.get("Speaker")
            text = (seg.get("Content") or "").strip()
            if not text:
                continue
            start, end = seg.get("Start", ""), seg.get("End", "")
            if spk != current:
                lines += ["", f"### Speaker {spk}"]
                current = spk
            lines.append(f"- `[{start} → {end}]` {text}")
    else:
        lines += ["## Raw output", "", "```", raw, "```"]

    pathlib.Path(output_path).write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"[oneshot] wrote {output_path} ({len(lines)} lines)", flush=True)
    print(f"[oneshot] total elapsed: {time.time() - t0:.1f}s", flush=True)


if __name__ == "__main__":
    main()
