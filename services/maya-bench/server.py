"""Maya2-native benchmark wrapper — same contract as the Vidya TTS service,
so backend/benchmark.js runs against it unchanged.

  POST /v1/tts   {text, language: hindi|marathi|english, format: mp3|wav}
                 -> audio + X-Audio-Seconds / X-Generation-Seconds headers
  POST /v1/ttfa  same body -> JSON timing of STREAMING first-chunk latency
                 (Maya's headline feature; Parler cannot do this at all)
  GET  /healthz  liveness
  GET  /readyz   readiness (503 until model loaded + warmed; 'failed' shows
                 the load error — on a T4 watch for bf16/sm_75 complaints)
  GET  /metrics  JSON counters (same fields as the Parler service)

Env: VOICE (default Jahnavi — warm/friendly, trained on hi+mr+en),
MAX_SEATS (default 4), CKPT (default maya-research/maya2-native),
MP3_BITRATE (64k), MAX_CHARS (800).
"""

import io
import logging
import os
import subprocess
import threading
import time

import soundfile as sf
from fastapi import FastAPI, HTTPException
from fastapi.responses import Response, JSONResponse
from pydantic import BaseModel

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("maya-bench")

CKPT = os.environ.get("CKPT", "maya-research/maya2-native")
VOICE = os.environ.get("VOICE", "Jahnavi")
MAX_SEATS = int(os.environ.get("MAX_SEATS", "4"))
MAX_CHARS = int(os.environ.get("MAX_CHARS", "800"))
MP3_BITRATE = os.environ.get("MP3_BITRATE", "64k")
SR = 24000
LANG = {"hindi": "hi", "marathi": "mr", "english": "en"}

ready = False
load_error = None
tts = None
_started = time.time()
_mlock = threading.Lock()
METRICS = {"requests_total": 0, "ok_total": 0, "errors_total": 0,
           "generation_seconds_sum": 0.0, "audio_seconds_sum": 0.0}


def _count(k, v=1.0):
    with _mlock:
        METRICS[k] += v


def _preflight():
    """Fail fast with a readable message if a cache dir isn't writable, and
    log free disk (weights are ~7 GB; small ephemeral disks fail mid-download)."""
    import shutil
    for var in ("HF_HOME", "TRITON_CACHE_DIR"):
        d = os.environ.get(var)
        if d:
            os.makedirs(d, exist_ok=True)
            probe = os.path.join(d, ".write_test")
            with open(probe, "w") as f:
                f.write("ok")
            os.remove(probe)
    free_gb = shutil.disk_usage(os.environ.get("HF_HOME", "/")).free / 1e9
    log.info("Cache dirs writable; free disk at HF_HOME: %.1f GB (need ~8 GB)", free_gb)
    if free_gb < 8:
        log.warning("LOW DISK: %.1f GB free — weight download may fail", free_gb)


def _load():
    global tts, ready, load_error
    try:
        _preflight()
        from maya3 import Maya3TTS
        log.info("Loading %s (max_seats=%d, depth_dtype=fp16) ...", CKPT, MAX_SEATS)
        t0 = time.time()
        # depth_dtype fp16: T4 (sm_75) has no native bf16 — the backbone is
        # bf16 regardless; if that fails on T4, /readyz will show the error.
        tts = Maya3TTS.from_pretrained(CKPT, max_seats=MAX_SEATS, depth_dtype="fp16")
        log.info("Loaded in %.1fs; voices: %s", time.time() - t0, getattr(tts, "voices", "?"))
        t0 = time.time()
        _ = tts.generate("नमस्ते! मैं विद्या हूँ।", lang="hi", voice=VOICE, normalize=True)
        log.info("Warm-up done in %.1fs", time.time() - t0)
        ready = True
    except Exception as e:  # noqa: BLE001
        load_error = f"{type(e).__name__}: {str(e)[:600]}"
        log.exception("load failed")


app = FastAPI(title="Maya2 benchmark wrapper")
threading.Thread(target=_load, daemon=True).start()


class Req(BaseModel):
    text: str
    language: str = "hindi"
    format: str = "mp3"
    voice_description: str | None = None  # accepted+ignored: contract parity


def _validate(req: Req):
    text = req.text.strip()
    if not text:
        raise HTTPException(400, "text is required")
    if len(text) > MAX_CHARS:
        raise HTTPException(413, f"text too long (max {MAX_CHARS})")
    lang = LANG.get(req.language.lower())
    if not lang:
        raise HTTPException(400, f"unknown language '{req.language}'")
    if not ready:
        raise HTTPException(503, "model not ready")
    return text, lang


@app.get("/healthz")
def healthz():
    return {"status": "ok", "device": "cuda"}


@app.get("/readyz")
def readyz():
    if load_error:
        return JSONResponse({"status": "failed", "error": load_error}, status_code=503)
    if not ready:
        return JSONResponse({"status": "loading"}, status_code=503)
    return {"status": "ready", "device": "cuda", "model_version": "maya2-native",
            "voice": VOICE, "max_seats": MAX_SEATS}


@app.get("/metrics")
def metrics():
    with _mlock:
        snap = dict(METRICS)
    g = snap["generation_seconds_sum"]
    snap.update({"model_version": "maya2-native", "voice": VOICE, "ready": ready,
                 "uptime_seconds": round(time.time() - _started, 1),
                 "rtf": round(snap["audio_seconds_sum"] / g, 3) if g else None})
    return snap


@app.post("/v1/tts")
def v1_tts(req: Req):
    _count("requests_total")
    text, lang = _validate(req)
    fmt = req.format.lower()
    if fmt not in ("mp3", "wav"):
        raise HTTPException(400, "format must be mp3 or wav")
    t0 = time.time()
    try:
        wav = tts.generate(text, lang=lang, voice=VOICE, normalize=True)
    except Exception as e:  # noqa: BLE001
        _count("errors_total")
        log.exception("generation failed")
        raise HTTPException(502, "synthesis failed") from e
    gen_s = time.time() - t0
    audio_s = float(len(wav)) / SR

    buf = io.BytesIO()
    sf.write(buf, wav, SR, format="WAV")
    body, mime = buf.getvalue(), "audio/wav"
    if fmt == "mp3":
        p = subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "wav", "-i", "pipe:0",
                            "-codec:a", "libmp3lame", "-b:a", MP3_BITRATE, "-ac", "1",
                            "-f", "mp3", "pipe:1"], input=body, capture_output=True)
        if p.returncode != 0:
            _count("errors_total")
            raise HTTPException(502, "encoding failed")
        body, mime = p.stdout, "audio/mpeg"

    _count("ok_total"); _count("generation_seconds_sum", gen_s); _count("audio_seconds_sum", audio_s)
    log.info("Generated %.1fs audio in %.2fs (%d chars, %s)", audio_s, gen_s, len(text), lang)
    return Response(body, media_type=mime, headers={
        "Cache-Control": "public, max-age=86400",
        "X-Audio-Seconds": f"{audio_s:.2f}",
        "X-Generation-Seconds": f"{gen_s:.2f}",
        "X-Model-Version": "maya2-native",
    })


@app.post("/v1/ttfa")
def v1_ttfa(req: Req):
    """Streaming benchmark: how fast does the FIRST audio chunk arrive?
    This is the number that decides whether openers/bridges become obsolete."""
    _count("requests_total")
    text, lang = _validate(req)
    t0 = time.time()
    first = None
    samples = 0
    try:
        for chunk in tts.stream(text, lang=lang, voice=VOICE, normalize=True):
            if first is None:
                first = time.time() - t0
            samples += len(chunk)
    except Exception as e:  # noqa: BLE001
        _count("errors_total")
        log.exception("stream failed")
        raise HTTPException(502, "stream failed") from e
    total = time.time() - t0
    audio_s = samples / SR
    _count("ok_total"); _count("generation_seconds_sum", total); _count("audio_seconds_sum", audio_s)
    return {"ttfa_ms": round((first or 0) * 1000, 1), "total_seconds": round(total, 2),
            "audio_seconds": round(audio_s, 2),
            "rtf": round(audio_s / total, 2) if total else None}
