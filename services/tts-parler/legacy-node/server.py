# Vidya TTS microservice — Indic Parler-TTS in a container.
# POST /api/tts {text, language, format?, voice_description?} -> MP3 (default) or WAV

import io
import os
import time
import logging
import subprocess

import torch
import soundfile as sf
from fastapi import FastAPI, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel
from parler_tts import ParlerTTSForConditionalGeneration
from transformers import AutoTokenizer

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("vidya-tts")

MODEL_DIR = os.environ.get("MODEL_DIR", "/models/indic-parler-tts")
DESC_TOKENIZER_DIR = os.environ.get("DESC_TOKENIZER_DIR", "/models/flan-t5-large")
MAX_CHARS = int(os.environ.get("MAX_CHARS", "800"))
MP3_BITRATE = os.environ.get("MP3_BITRATE", "64k")

# Vidya's voice — Sunita across all languages. Freeze these strings.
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

device = "cuda" if torch.cuda.is_available() else "cpu"
dtype = torch.float16 if device == "cuda" else torch.float32

log.info("Loading model from %s on %s ...", MODEL_DIR, device)
t0 = time.time()
try:
    # SDPA attention: faster than the default on T4 (Flash-Attention needs newer GPUs)
    model = ParlerTTSForConditionalGeneration.from_pretrained(
        MODEL_DIR, torch_dtype=dtype, attn_implementation="sdpa"
    ).to(device)
    log.info("Using SDPA attention")
except Exception as e:
    log.warning("SDPA unavailable (%s), falling back to default attention", e)
    model = ParlerTTSForConditionalGeneration.from_pretrained(
        MODEL_DIR, torch_dtype=dtype
    ).to(device)
model.eval()
prompt_tokenizer = AutoTokenizer.from_pretrained(MODEL_DIR)
desc_tokenizer = AutoTokenizer.from_pretrained(DESC_TOKENIZER_DIR)
log.info("Model loaded in %.1fs", time.time() - t0)
SAMPLE_RATE = model.config.sampling_rate


def generate_audio(text: str, voice: str):
    desc_ids = desc_tokenizer(voice, return_tensors="pt").input_ids.to(device)
    prompt_ids = prompt_tokenizer(text, return_tensors="pt").input_ids.to(device)
    with torch.no_grad():
        audio = model.generate(input_ids=desc_ids, prompt_input_ids=prompt_ids)
    return audio.to(torch.float32).cpu().numpy().squeeze()


def to_wav_bytes(audio) -> bytes:
    buf = io.BytesIO()
    sf.write(buf, audio, SAMPLE_RATE, format="WAV")
    return buf.getvalue()


def wav_to_mp3(wav_bytes: bytes) -> bytes:
    proc = subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-f", "wav", "-i", "pipe:0",
         "-codec:a", "libmp3lame", "-b:a", MP3_BITRATE, "-ac", "1", "-f", "mp3", "pipe:1"],
        input=wav_bytes, capture_output=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed: {proc.stderr.decode()[:300]}")
    return proc.stdout


# Warm-up: first generation on a fresh GPU is slow (kernel compilation).
# Do it now so the first student request is already fast.
log.info("Warming up ...")
t0 = time.time()
_ = generate_audio("नमस्ते!", VOICES["hindi"])
log.info("Warm-up done in %.1fs", time.time() - t0)

app = FastAPI(title="Vidya TTS")


class TTSRequest(BaseModel):
    text: str
    language: str = "hindi"               # hindi | marathi | english
    format: str = "mp3"                   # mp3 (default) | wav
    voice_description: str | None = None  # testing override


@app.get("/healthz")
def healthz():
    return {"status": "ok", "device": device}


@app.post("/api/tts")
def tts(req: TTSRequest):
    text = req.text.strip()
    if not text:
        raise HTTPException(400, "text is required")
    if len(text) > MAX_CHARS:
        raise HTTPException(413, f"text too long (max {MAX_CHARS} chars)")
    voice = req.voice_description or VOICES.get(req.language.lower())
    if not voice:
        raise HTTPException(400, f"unknown language '{req.language}'")
    fmt = req.format.lower()
    if fmt not in ("mp3", "wav"):
        raise HTTPException(400, "format must be mp3 or wav")

    t0 = time.time()
    audio = generate_audio(text, voice)
    gen_s = time.time() - t0
    audio_s = len(audio) / SAMPLE_RATE

    wav = to_wav_bytes(audio)
    if fmt == "mp3":
        body, mime = wav_to_mp3(wav), "audio/mpeg"
    else:
        body, mime = wav, "audio/wav"

    log.info("Generated %.1fs audio in %.1fs (%d chars, %s, %s, %d bytes)",
             audio_s, gen_s, len(text), req.language, fmt, len(body))
    return Response(content=body, media_type=mime,
                    headers={"Cache-Control": "public, max-age=86400",
                             "X-Audio-Seconds": f"{audio_s:.1f}",
                             "X-Generation-Seconds": f"{gen_s:.1f}"})