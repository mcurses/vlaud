#!/usr/bin/env python3
"""Batch transcription: load VibeVoice once, process N audio files.

Usage: batch_oneshot.py <audio1> <out1> <audio2> <out2> ...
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
ATTN_IMPL = {"acoustic_tokenizer_encoder": "eager", "": "sdpa"}


def transcribe_one(processor, model, audio_path: str, output_path: str):
    print(f"[batch] preprocessing {audio_path}...", flush=True)
    t0 = time.time()
    inputs = processor.apply_transcription_request(audio=audio_path).to(model.device, model.dtype)
    print(f"[batch]   preproc {time.time()-t0:.1f}s", flush=True)

    print(f"[batch] generating (max_new_tokens={MAX_NEW_TOKENS})...", flush=True)
    t1 = time.time()
    with torch.no_grad():
        output_ids = model.generate(**inputs, max_new_tokens=MAX_NEW_TOKENS)
    print(f"[batch]   gen {time.time()-t1:.1f}s", flush=True)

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
            s2, e2 = seg.get("Start", ""), seg.get("End", "")
            if spk != current:
                lines += ["", f"### Speaker {spk}"]
                current = spk
            lines.append(f"- `[{s2} → {e2}]` {text}")
    else:
        lines += ["## Raw output", "", "```", raw, "```"]
    pathlib.Path(output_path).write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"[batch]   wrote {output_path} ({len(lines)} lines)", flush=True)
    # Free GPU memory between files
    del inputs, output_ids, generated_ids
    if torch.cuda.is_available():
        torch.cuda.empty_cache()


def main():
    args = sys.argv[1:]
    if len(args) < 2 or len(args) % 2 != 0:
        sys.exit("Usage: batch_oneshot.py <audio1> <out1> [<audio2> <out2> ...]")
    pairs = [(args[i], args[i + 1]) for i in range(0, len(args), 2)]

    print(f"[batch] CUDA: {torch.cuda.is_available()}, GPU: {torch.cuda.get_device_name(0) if torch.cuda.is_available() else 'CPU'}", flush=True)
    t0 = time.time()
    print(f"[batch] loading processor from {MODEL_ID}...", flush=True)
    processor = AutoProcessor.from_pretrained(MODEL_ID)
    print(f"[batch] loading model from {MODEL_ID}...", flush=True)
    model = VibeVoiceAsrForConditionalGeneration.from_pretrained(
        MODEL_ID,
        dtype=torch.bfloat16,
        device_map="auto",
        attn_implementation=ATTN_IMPL,
    ).eval()
    print(f"[batch] model ready ({time.time()-t0:.1f}s).", flush=True)

    for i, (audio, out) in enumerate(pairs, 1):
        print(f"[batch] === {i}/{len(pairs)}: {audio} -> {out} ===", flush=True)
        try:
            transcribe_one(processor, model, audio, out)
        except Exception as e:
            print(f"[batch]   ERROR on {audio}: {e}", flush=True)

    print(f"[batch] total elapsed: {time.time()-t0:.1f}s", flush=True)


if __name__ == "__main__":
    main()
