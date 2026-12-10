"""Vidya TTS — FastAPI inference service (plan: Phase 1, batch size 1).

Endpoints:
  POST /v1/tts   — generate audio (alias: /api/tts for older clients)
  GET  /healthz  — liveness: process is up (true even while model loads)
  GET  /readyz   — readiness: model loaded + warm-up done
  GET  /metrics  — JSON counters (keep ingress internal; not for public access)

Concurrency: a bounded semaphore (INFERENCE_CONCURRENCY) limits simultaneous
generations; beyond MAX_PENDING waiting requests the service answers 429 so
load sheds instead of queueing unboundedly.
"""

import logging
import os
import threading
import time

from fastapi import FastAPI, HTTPException
from fastapi.responses import Response, JSONResponse

from . import model
from .audio import to_wav_bytes, wav_to_mp3
from .schemas import TTSRequest

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("vidya-tts")

MAX_CHARS = int(os.environ.get("MAX_CHARS", "800"))
# Benchmarked on T4 (2026-12-03, 36 sentences): one generation saturates the
# GPU; 3-at-once TRIPLES latency and LOWERS throughput (0.79 -> 0.58 audio-s/s).
# One at a time per replica is strictly better — scale out, not in-replica.
# Keep the Azure scale rule's concurrent requests at 1 to match.
INFERENCE_CONCURRENCY = int(os.environ.get("INFERENCE_CONCURRENCY", "1"))
MAX_PENDING = int(os.environ.get("MAX_PENDING", "3"))

_SUNITA = (
    "Sunita, a young Indian woman, speaks in a bright, warm and cheerful "
    "voice with a slightly high pitch, like an enthusiastic young teacher "
    "talking to children. She speaks slightly fast, clearly and expressively, "
    "with very clear audio and no background noise."
)
VOICES = {
    "hindi": os.environ.get("VOICE_HINDI", _SUNITA),
    "marathi": os.environ.get("VOICE_MARATHI", _SUNITA),
    "english": os.environ.get("VOICE_ENGLISH", _SUNITA),
}

_sem = threading.Semaphore(INFERENCE_CONCURRENCY)
_admission = threading.Lock()
_in_service = 0  # running + waiting on the semaphore
_started = time.time()

_mlock = threading.Lock()
METRICS = {
    "requests_total": 0,
    "ok_total": 0,
    "errors_total": 0,
    "overload_total": 0,
    "rejected_total": 0,          # 4xx validation
    "generation_seconds_sum": 0.0,
    "audio_seconds_sum": 0.0,
    "queue_wait_seconds_sum": 0.0,
}


def _count(key, inc=1.0):
    with _mlock:
        METRICS[key] += inc


app = FastAPI(title="Vidya TTS", version=model.MODEL_VERSION)
model.load_in_background()


@app.get("/healthz")
def healthz():
    return {"status": "ok", "device": model.DEVICE}


@app.get("/readyz")
def readyz():
    if model.load_error:
        return JSONResponse({"status": "failed", "error": model.load_error}, status_code=503)
    if not model.ready:
        return JSONResponse({"status": "loading"}, status_code=503)
    return {"status": "ready", "device": model.DEVICE, "model_version": model.MODEL_VERSION}


@app.get("/metrics")
def metrics():
    with _mlock:
        snap = dict(METRICS)
    snap.update({
        "device": model.DEVICE,
        "model_version": model.MODEL_VERSION,
        "ready": model.ready,
        "inference_concurrency": INFERENCE_CONCURRENCY,
        "in_service_now": _in_service,
        "uptime_seconds": round(time.time() - _started, 1),
        "rtf": round(snap["audio_seconds_sum"] / snap["generation_seconds_sum"], 3)
               if snap["generation_seconds_sum"] else None,
    })
    return snap


def _tts(req: TTSRequest):
    global _in_service
    _count("requests_total")

    text = req.text.strip()
    if not text:
        _count("rejected_total"); raise HTTPException(400, "text is required")
    if len(text) > MAX_CHARS:
        _count("rejected_total"); raise HTTPException(413, f"text too long (max {MAX_CHARS} chars)")
    voice = req.voice_description or VOICES.get(req.language.lower())
    if not voice:
        _count("rejected_total"); raise HTTPException(400, f"unknown language '{req.language}'")
    fmt = req.format.lower()
    if fmt not in ("mp3", "wav"):
        _count("rejected_total"); raise HTTPException(400, "format must be mp3 or wav")
    if not model.ready:
        _count("rejected_total"); raise HTTPException(503, "model not ready")

    # Bounded admission: shed load instead of queueing without limit.
    with _admission:
        if _in_service >= INFERENCE_CONCURRENCY + MAX_PENDING:
            _count("overload_total")
            raise HTTPException(429, "server busy, retry shortly",
                                headers={"Retry-After": "2"})
        _in_service += 1
    try:
        q0 = time.time()
        with _sem:
            _count("queue_wait_seconds_sum", time.time() - q0)
            t0 = time.time()
            try:
                audio, sr = model.generate(text, voice)
            except Exception as e:  # noqa: BLE001
                _count("errors_total")
                log.exception("generation failed")
                raise HTTPException(502, "synthesis failed") from e
            gen_s = time.time() - t0
    finally:
        with _admission:
            _in_service -= 1

    audio_s = float(len(audio)) / sr
    wav = to_wav_bytes(audio, sr)
    if fmt == "mp3":
        try:
            body, mime = wav_to_mp3(wav), "audio/mpeg"
        except Exception as e:  # noqa: BLE001
            _count("errors_total")
            log.exception("encoding failed")
            raise HTTPException(502, "audio encoding failed") from e
    else:
        body, mime = wav, "audio/wav"

    _count("ok_total"); _count("generation_seconds_sum", gen_s); _count("audio_seconds_sum", audio_s)
    log.info("Generated %.1fs audio in %.1fs (%d chars, %s, %s, %d bytes)",
             audio_s, gen_s, len(text), req.language, fmt, len(body))
    return Response(content=body, media_type=mime, headers={
        "Cache-Control": "public, max-age=86400",
        "X-Audio-Seconds": f"{audio_s:.2f}",
        "X-Generation-Seconds": f"{gen_s:.2f}",
        "X-Model-Version": model.MODEL_VERSION,
    })


@app.post("/v1/tts")
def tts_v1(req: TTSRequest):
    return _tts(req)


@app.post("/api/tts")  # backward-compatible alias for existing clients
def tts_legacy(req: TTSRequest):
    return _tts(req)
