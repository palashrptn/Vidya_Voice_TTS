"""Vidya TTS — Maya2-native inference service.

Endpoints:
  POST /v1/tts         complete clip (mp3|wav) + X-Audio-Seconds, X-Generation-Seconds
                       (/api/tts kept as a legacy alias)
  POST /v1/tts/stream  MP3 streamed while it is generated (first audio ~100 ms on T4)
  GET  /healthz        liveness: process up (200 even while the model loads)
  GET  /readyz         readiness: 200 only after load + warm-up
  GET  /metrics        JSON counters. Keep ingress internal.

Every audio response carries X-Model-Version and X-Voice. The backend checks
both before caching, so audio is never stored under the wrong cache key.

Admission: up to INFERENCE_CONCURRENCY requests generate at once (the engine
batches them on the GPU); up to MAX_PENDING more wait; beyond that -> 429.
"""

import logging
import os
import threading
import time
import weakref

from fastapi import FastAPI, HTTPException
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response, StreamingResponse

from . import engine
from .audio import Mp3Stream, to_wav_bytes, wav_to_mp3
from .schemas import TTSRequest

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("vidya-tts")

MAX_CHARS = int(os.environ.get("MAX_CHARS", "800"))
INFERENCE_CONCURRENCY = int(os.environ.get("INFERENCE_CONCURRENCY", str(engine.MAX_SEATS)))
MAX_PENDING = int(os.environ.get("MAX_PENDING", "8"))

_sem = threading.Semaphore(INFERENCE_CONCURRENCY)
_admission = threading.Lock()
_in_service = 0
_started = time.time()

_mlock = threading.Lock()
METRICS = {
    "requests_total": 0, "ok_total": 0, "errors_total": 0,
    "overload_total": 0, "rejected_total": 0,
    "stream_total": 0, "ttfa_ms_sum": 0.0,
    "generation_seconds_sum": 0.0, "audio_seconds_sum": 0.0,
    "queue_wait_seconds_sum": 0.0,
}


def _count(key, inc=1.0):
    with _mlock:
        METRICS[key] += inc


app = FastAPI(title="Vidya TTS (Maya2)", version=engine.MODEL_VERSION)
engine.load_in_background()


@app.get("/healthz")
def healthz():
    return {"status": "ok"}


@app.get("/readyz")
def readyz():
    if engine.load_error:
        return JSONResponse({"status": "failed", "error": engine.load_error}, status_code=503)
    if not engine.ready:
        return JSONResponse({"status": "loading"}, status_code=503)
    return {"status": "ready", "model_version": engine.MODEL_VERSION,
            "voice": engine.DEFAULT_VOICE, "max_seats": engine.MAX_SEATS}


@app.get("/metrics")
def metrics():
    with _mlock:
        m = dict(METRICS)
    g = m["generation_seconds_sum"]
    m.update({
        "model_version": engine.MODEL_VERSION, "voice": engine.DEFAULT_VOICE,
        "ready": engine.ready, "inference_concurrency": INFERENCE_CONCURRENCY,
        "max_pending": MAX_PENDING, "in_service_now": _in_service,
        "uptime_seconds": round(time.time() - _started, 1),
        "rtf": round(m["audio_seconds_sum"] / g, 3) if g else None,
        "avg_ttfa_ms": round(m["ttfa_ms_sum"] / m["stream_total"], 1) if m["stream_total"] else None,
    })
    return m


def _validate(req: TTSRequest):
    text = req.text.strip()
    if not text:
        _count("rejected_total"); raise HTTPException(400, "text is required")
    if len(text) > MAX_CHARS:
        _count("rejected_total"); raise HTTPException(413, f"text too long (max {MAX_CHARS} chars)")
    lang = engine.LANG_CODES.get(req.language.strip().lower())
    if not lang:
        _count("rejected_total"); raise HTTPException(400, f"unknown language '{req.language}'")
    voice = (req.voice or engine.DEFAULT_VOICE).strip()
    if engine.voices and voice not in engine.voices:
        _count("rejected_total"); raise HTTPException(400, f"unknown voice '{voice}'")
    if not engine.ready:
        _count("rejected_total"); raise HTTPException(503, "model not ready")
    return text, lang, voice


def _admit():
    """Reserve a place (running or waiting) or raise 429."""
    global _in_service
    with _admission:
        if _in_service >= INFERENCE_CONCURRENCY + MAX_PENDING:
            _count("overload_total")
            raise HTTPException(429, "server busy, retry shortly", headers={"Retry-After": "2"})
        _in_service += 1


def _leave():
    global _in_service
    with _admission:
        _in_service -= 1


def _headers(voice):
    return {"X-Model-Version": engine.MODEL_VERSION, "X-Voice": voice,
            "Cache-Control": "public, max-age=86400"}


def _tts(req: TTSRequest):
    _count("requests_total")
    text, lang, voice = _validate(req)
    fmt = req.format.lower()
    if fmt not in ("mp3", "wav"):
        _count("rejected_total"); raise HTTPException(400, "format must be mp3 or wav")
    _admit()
    try:
        q0 = time.time()
        with _sem:
            _count("queue_wait_seconds_sum", time.time() - q0)
            t0 = time.time()
            try:
                audio = engine.generate(text, lang, voice)
            except Exception as e:  # noqa: BLE001
                _count("errors_total"); log.exception("generation failed")
                raise HTTPException(502, "synthesis failed") from e
            gen_s = time.time() - t0
    finally:
        _leave()

    audio_s = len(audio) / engine.SAMPLE_RATE
    wav = to_wav_bytes(audio, engine.SAMPLE_RATE)
    if fmt == "mp3":
        try:
            body, mime = wav_to_mp3(wav), "audio/mpeg"
        except Exception as e:  # noqa: BLE001
            _count("errors_total"); log.exception("encoding failed")
            raise HTTPException(502, "audio encoding failed") from e
    else:
        body, mime = wav, "audio/wav"

    _count("ok_total"); _count("generation_seconds_sum", gen_s); _count("audio_seconds_sum", audio_s)
    log.info("Generated %.2fs audio in %.2fs (%d chars, %s, %s, %s)",
             audio_s, gen_s, len(text), lang, voice, fmt)
    return Response(content=body, media_type=mime, headers={
        **_headers(voice),
        "X-Audio-Seconds": f"{audio_s:.2f}",
        "X-Generation-Seconds": f"{gen_s:.2f}",
    })


@app.post("/v1/tts")
def tts_v1(req: TTSRequest):
    return _tts(req)


@app.post("/api/tts")  # legacy alias
def tts_legacy(req: TTSRequest):
    return _tts(req)


@app.post("/v1/tts/stream")
async def tts_stream(req: TTSRequest):
    """MP3 bytes as they are generated. Status and headers are sent before the
    audio, so a failure mid-stream shows up as an aborted connection (and in
    /metrics errors_total), not as an HTTP error code.

    Async on purpose: when the client disconnects, Starlette cancels this
    response, the generator's finally runs at once, ffmpeg is killed and the
    engine stream is closed, so the GPU stops working for a listener who left.
    (A sync generator here leaked the slot until the abandoned sentence ended.)"""
    _count("requests_total")
    text, lang, voice = _validate(req)
    _admit()
    q0 = time.time()
    await run_in_threadpool(_sem.acquire)
    _count("queue_wait_seconds_sum", time.time() - q0)

    t0 = time.time()
    mp3 = Mp3Stream(engine.stream(text, lang, voice), engine.SAMPLE_RATE)
    chunks = iter(mp3)
    released = threading.Event()

    def release():
        if not released.is_set():
            released.set()
            _sem.release()
            _leave()

    async def body():
        first = None
        outcome = "aborted"  # client left, unless we finish or fail first
        try:
            while True:
                data = await run_in_threadpool(next, chunks, None)
                if data is None:
                    break
                if first is None:
                    first = time.time() - t0
                yield data
            if mp3.stats["error"] or first is None:
                outcome = "failed"
                # Raising aborts the HTTP connection without a clean end, so
                # the backend sees an error and never caches a truncated clip.
                raise RuntimeError(mp3.stats["error"] or "no audio produced")
            outcome = "ok"
        finally:
            mp3.close()
            total = time.time() - t0
            audio_s = mp3.stats["samples"] / engine.SAMPLE_RATE
            if outcome == "ok":
                _count("ok_total"); _count("stream_total"); _count("ttfa_ms_sum", first * 1000)
                _count("generation_seconds_sum", total); _count("audio_seconds_sum", audio_s)
                log.info("Streamed %.2fs audio in %.2fs, first audio %.0f ms (%d chars, %s, %s)",
                         audio_s, total, first * 1000, len(text), lang, voice)
            elif outcome == "failed":
                _count("errors_total")
                log.error("stream failed after %.2fs: %s", total, mp3.stats["error"] or "no audio produced")
            else:
                log.info("stream cancelled by client after %.2fs; engine stopped", total)
            release()

    gen = body()
    # If the client disconnects before streaming starts, body()'s finally never
    # runs; this releases the GPU slot whenever the generator is discarded.
    weakref.finalize(gen, lambda: (mp3.close(), release()))
    return StreamingResponse(gen, media_type="audio/mpeg", headers=_headers(voice))
