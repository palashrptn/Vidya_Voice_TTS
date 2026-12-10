"""Model lifecycle: load once at startup, warm up, then serve generate().

NOTE: torch.compile + padded static shapes was tried and REVERTED: padding the
prompt corrupts this model's output — it keeps "speaking" past the end of
short sentences (verified on CPU and MPS, 2026-12-02). Do not reintroduce
without listening tests on a real GPU.
"""

import logging
import os
import threading
import time

import torch
from parler_tts import ParlerTTSForConditionalGeneration
from transformers import AutoTokenizer

log = logging.getLogger("vidya-tts.model")

MODEL_DIR = os.environ.get("MODEL_DIR", "/models/indic-parler-tts")
DESC_TOKENIZER_DIR = os.environ.get("DESC_TOKENIZER_DIR", "/models/flan-t5-large")
MODEL_VERSION = os.environ.get("MODEL_VERSION", "indic-parler-tts-v1")
WARMUP = os.environ.get("WARMUP", "1") != "0"

if torch.cuda.is_available():
    DEVICE, DTYPE = "cuda", torch.float16  # fp16 on GPU: ~2x memory/speed
elif torch.backends.mps.is_available():
    DEVICE, DTYPE = "mps", torch.float32   # local Mac testing
else:
    DEVICE, DTYPE = "cpu", torch.float32

_WARM_VOICE = (
    "Sunita, a young Indian woman, speaks in a bright, warm and cheerful "
    "voice with a slightly high pitch, like an enthusiastic young teacher "
    "talking to children. She speaks slightly fast, clearly and expressively, "
    "with very clear audio and no background noise."
)

ready = False
load_error: str | None = None
_model = None
_prompt_tokenizer = None
_desc_tokenizer = None
SAMPLE_RATE: int | None = None


def _load():
    global _model, _prompt_tokenizer, _desc_tokenizer, SAMPLE_RATE, ready, load_error
    try:
        log.info("Loading model from %s on %s ...", MODEL_DIR, DEVICE)
        t0 = time.time()
        try:
            # SDPA attention: fastest supported path on T4 (Flash-Attention is not)
            _model = ParlerTTSForConditionalGeneration.from_pretrained(
                MODEL_DIR, torch_dtype=DTYPE, attn_implementation="sdpa"
            ).to(DEVICE)
            log.info("Using SDPA attention")
        except Exception as e:  # noqa: BLE001
            log.warning("SDPA unavailable (%s), using default attention", e)
            _model = ParlerTTSForConditionalGeneration.from_pretrained(
                MODEL_DIR, torch_dtype=DTYPE
            ).to(DEVICE)
        _model.eval()
        _prompt_tokenizer = AutoTokenizer.from_pretrained(MODEL_DIR)
        _desc_tokenizer = AutoTokenizer.from_pretrained(DESC_TOKENIZER_DIR)
        SAMPLE_RATE = _model.config.sampling_rate
        log.info("Model loaded in %.1fs", time.time() - t0)

        if WARMUP:
            log.info("Warming up ...")
            t0 = time.time()
            generate("नमस्ते!", _WARM_VOICE)
            log.info("Warm-up done in %.1fs", time.time() - t0)
        ready = True
    except Exception as e:  # noqa: BLE001
        load_error = str(e)[:500]
        log.exception("Model load failed")


def load_in_background():
    """Start loading without blocking the HTTP server, so /healthz answers
    (liveness) while /readyz stays false (readiness) until warm-up succeeds."""
    threading.Thread(target=_load, name="model-loader", daemon=True).start()


def generate(text: str, voice: str):
    """One request, batch size 1. Returns (float32 numpy audio, sample_rate)."""
    desc_ids = _desc_tokenizer(voice, return_tensors="pt").input_ids.to(DEVICE)
    prompt_ids = _prompt_tokenizer(text, return_tensors="pt").input_ids.to(DEVICE)
    with torch.inference_mode():
        audio = _model.generate(input_ids=desc_ids, prompt_input_ids=prompt_ids)
    return audio.to(torch.float32).cpu().numpy().squeeze(), SAMPLE_RATE
