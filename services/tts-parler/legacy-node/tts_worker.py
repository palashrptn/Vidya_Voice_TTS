# Vidya TTS inference worker — owned by server.js (Node/Express).
# Protocol: JSON lines on stdin  {"id", "text", "voice"}
#           JSON lines on stdout {"id", "path", "audio_seconds", "generation_seconds"}
#                                or {"id", "error"}
# Emits {"event": "ready", "device": ...} once the model is loaded and warmed up.
# All logging goes to stderr; stdout is reserved for the protocol.

import json
import os
import sys
import tempfile
import threading
import time
import logging
from concurrent.futures import ThreadPoolExecutor

import torch
import soundfile as sf
from parler_tts import ParlerTTSForConditionalGeneration
from transformers import AutoTokenizer

logging.basicConfig(level=logging.INFO, stream=sys.stderr)
log = logging.getLogger("tts-worker")

MODEL_DIR = os.environ.get("MODEL_DIR", "/models/indic-parler-tts")
DESC_TOKENIZER_DIR = os.environ.get("DESC_TOKENIZER_DIR", "/models/flan-t5-large")
WARMUP = os.environ.get("WARMUP", "1") != "0"
# One T4 runs ~2-4 generations at once before slowing; Azure routes ~3 per replica.
WORKER_THREADS = int(os.environ.get("WORKER_THREADS", "3"))
# NOTE: torch.compile + static shapes was tried and REVERTED: padding the
# prompt (required for shape reuse) corrupts this model's output — it keeps
# "speaking" past the end of short sentences (verified on CPU and MPS,
# 2026-12-02). Do not reintroduce without listening tests on real GPU.

if torch.cuda.is_available():
    device, dtype = "cuda", torch.float16  # fp16 on GPU: ~2x memory/speed
elif torch.backends.mps.is_available():
    device, dtype = "mps", torch.float32   # local Mac testing
else:
    device, dtype = "cpu", torch.float32

log.info("Loading model from %s on %s ...", MODEL_DIR, device)
t0 = time.time()
try:
    # SDPA attention: fastest path supported on T4 (Flash-Attention is not)
    model = ParlerTTSForConditionalGeneration.from_pretrained(
        MODEL_DIR, torch_dtype=dtype, attn_implementation="sdpa"
    ).to(device)
    log.info("Using SDPA attention")
except Exception as e:
    log.warning("SDPA unavailable (%s), using default attention", e)
    model = ParlerTTSForConditionalGeneration.from_pretrained(
        MODEL_DIR, torch_dtype=dtype
    ).to(device)
model.eval()
prompt_tokenizer = AutoTokenizer.from_pretrained(MODEL_DIR)
desc_tokenizer = AutoTokenizer.from_pretrained(DESC_TOKENIZER_DIR)
SAMPLE_RATE = model.config.sampling_rate
log.info("Model loaded in %.1fs", time.time() - t0)


def generate_audio(text: str, voice: str):
    desc_ids = desc_tokenizer(voice, return_tensors="pt").input_ids.to(device)
    prompt_ids = prompt_tokenizer(text, return_tensors="pt").input_ids.to(device)
    with torch.no_grad():
        audio = model.generate(input_ids=desc_ids, prompt_input_ids=prompt_ids)
    return audio.to(torch.float32).cpu().numpy().squeeze()


_WARM_VOICE = (
    "Sunita, a young Indian woman, speaks in a bright, warm and cheerful "
    "voice with a slightly high pitch, like an enthusiastic young teacher "
    "talking to children. She speaks slightly fast, clearly and expressively, "
    "with very clear audio and no background noise."
)

if WARMUP:
    log.info("Warming up ...")
    t0 = time.time()
    _ = generate_audio("नमस्ते!", _WARM_VOICE)
    log.info("Warm-up done in %.1fs", time.time() - t0)

_stdout_lock = threading.Lock()


def _reply(obj):
    with _stdout_lock:
        print(json.dumps(obj), flush=True)


def handle(req):
    rid = req.get("id")
    try:
        t0 = time.time()
        audio = generate_audio(req["text"], req["voice"])
        gen_s = time.time() - t0
        audio_s = float(len(audio)) / SAMPLE_RATE
        fd, path = tempfile.mkstemp(suffix=".wav", prefix="vidya-tts-")
        os.close(fd)
        sf.write(path, audio, SAMPLE_RATE, format="WAV")
        _reply({
            "id": rid, "path": path,
            "audio_seconds": round(audio_s, 2),
            "generation_seconds": round(gen_s, 2),
        })
    except Exception as e:  # noqa: BLE001 — report any failure to the server
        log.exception("generation failed")
        _reply({"id": rid, "error": str(e)[:300]})


print(json.dumps({"event": "ready", "device": device}), flush=True)

# Requests overlap on the GPU (the GIL releases during CUDA/BLAS work),
# matching the ~3-concurrent-generations-per-replica scaling assumption.
pool = ThreadPoolExecutor(max_workers=WORKER_THREADS)
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    pool.submit(handle, json.loads(line))
