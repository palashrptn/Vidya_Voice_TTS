"""Maya2-native engine lifecycle: load once (offline, baked weights), warm up
every path a student request can take, then serve generate() / stream().

Measured on the Azure T4 (2026-12-03, 36 sentences): RTF 2.03, p50 1.66 s per
sentence, streaming first audio ~105 ms, 3 concurrent requests batched with no
throughput loss. Parler-TTS on the same T4: RTF 0.76.
"""

import logging
import os
import threading
import time

import numpy as np

log = logging.getLogger("vidya-tts.engine")

CKPT = os.environ.get("CKPT", "maya-research/maya2-native")
MODEL_VERSION = os.environ.get("MODEL_VERSION", "maya2-native-1.0")
DEFAULT_VOICE = os.environ.get("VOICE", "Charvi")
# Concurrent generations the engine batches on the GPU. VRAM per the Maya
# docs: 4 seats ~8.5 GB, 8 seats ~10 GB of the T4's 16 GB. Re-benchmark before
# raising.
MAX_SEATS = int(os.environ.get("MAX_SEATS", "4"))
WARMUP = os.environ.get("WARMUP", "1") != "0"
SAMPLE_RATE = 24000

LANG_CODES = {"hindi": "hi", "marathi": "mr", "english": "en",
              "hi": "hi", "mr": "mr", "en": "en"}

_WARM_LINES = {
    "hi": "नमस्ते! मैं विद्या हूँ।",
    "mr": "नमस्कार! मी विद्या आहे.",
    "en": "Hello! I am Vidya.",
}

ready = False
load_error = None
voices: list[str] = []
_tts = None


def _load():
    global _tts, ready, load_error, voices
    try:
        from maya3 import Maya3TTS
        log.info("Loading %s (max_seats=%d, depth_dtype=fp16, voice=%s) ...",
                 CKPT, MAX_SEATS, DEFAULT_VOICE)
        t0 = time.time()
        # depth_dtype fp16: the T4 has no native bf16; verified working on T4.
        _tts = Maya3TTS.from_pretrained(CKPT, max_seats=MAX_SEATS, depth_dtype="fp16")
        try:
            voices = sorted(str(v) for v in (_tts.voices or []))
        except Exception:  # noqa: BLE001
            voices = []
        log.info("Loaded in %.1fs; voices: %s", time.time() - t0, voices or "unknown")
        if voices and DEFAULT_VOICE not in voices:
            raise ValueError(f"VOICE={DEFAULT_VOICE!r} is not a built-in voice: {voices}")

        if WARMUP:
            # Warm both paths in all three languages: the first call per path
            # pays Triton/CUDA-graph setup (measured: first stream 226 ms vs
            # 105 ms after). Students must never pay that.
            t0 = time.time()
            for code, line in _WARM_LINES.items():
                generate(line, code, DEFAULT_VOICE)
                for _ in stream(line, code, DEFAULT_VOICE):
                    pass
            log.info("Warm-up (3 languages x generate+stream) done in %.1fs", time.time() - t0)
        ready = True
    except Exception as e:  # noqa: BLE001
        load_error = f"{type(e).__name__}: {str(e)[:600]}"
        log.exception("Model load failed")


def load_in_background():
    threading.Thread(target=_load, name="model-loader", daemon=True).start()


def generate(text: str, lang: str, voice: str) -> np.ndarray:
    """Complete clip: float32 mono at 24 kHz."""
    wav = _tts.generate(text, lang=lang, voice=voice, normalize=True)
    return np.asarray(wav, dtype=np.float32).reshape(-1)


def _to_int16_bytes(chunk) -> bytes:
    if isinstance(chunk, (bytes, bytearray)):
        return bytes(chunk)
    if hasattr(chunk, "detach"):  # torch tensor
        chunk = chunk.detach().cpu().numpy()
    a = np.asarray(chunk).reshape(-1)
    if a.dtype.kind == "f":
        a = (np.clip(a, -1.0, 1.0) * 32767.0).astype(np.int16)
    elif a.dtype != np.int16:
        a = a.astype(np.int16)
    return a.tobytes()


def stream(text: str, lang: str, voice: str):
    """Yields raw PCM s16le mono 24 kHz byte chunks (~80 ms each) as generated."""
    for chunk in _tts.stream(text, lang=lang, voice=voice, normalize=True):
        b = _to_int16_bytes(chunk)
        if b:
            yield b
