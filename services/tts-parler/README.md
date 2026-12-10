# Vidya TTS — inference service (FastAPI, plan Phase 1)

One independent Python container: FastAPI + Indic Parler-TTS, batch size 1,
bounded concurrency. The Node.js backend (see `../../backend/`) owns sentence
splitting, caching, ordering and playback; this service only generates audio.

```
services/tts-parler/
├── app/
│   ├── main.py      FastAPI: /v1/tts, /healthz, /readyz, /metrics, admission control
│   ├── model.py     load once at startup, warm-up, generate() (batch 1)
│   ├── audio.py     WAV encode + MP3 via ffmpeg
│   └── schemas.py   request model
├── requirements.txt
├── Dockerfile
└── models/          (indic-parler-tts + flan-t5-large tokenizer files)
```

## API

| Endpoint | Purpose |
|---|---|
| `POST /v1/tts` | `{text ≤800, language: hindi\|marathi\|english, format: mp3\|wav, voice_description?}` → audio bytes + `X-Audio-Seconds`, `X-Generation-Seconds`, `X-Model-Version` (`/api/tts` is a legacy alias) |
| `GET /healthz` | Liveness — process is up (200 even while model loads) |
| `GET /readyz` | Readiness — 200 only after model load + warm-up |
| `GET /metrics` | JSON counters: requests, errors, 429s, generation/audio seconds, live RTF. Keep internal. |

Overload: beyond `INFERENCE_CONCURRENCY` (3) running + `MAX_PENDING` (8)
waiting requests, responds 429 with `Retry-After` instead of queueing.

## Environment

| Variable | Default | |
|---|---|---|
| MAX_CHARS | 800 | |
| INFERENCE_CONCURRENCY | 1 | benchmarked on T4: >1 triples latency AND lowers throughput |
| MAX_PENDING | 3 | admission bound; beyond it -> 429 (backend retries once) |
| MP3_BITRATE | 64k | |
| MODEL_VERSION | indic-parler-tts-v1 | part of backend cache keys |
| VOICE_HINDI / VOICE_MARATHI / VOICE_ENGLISH | frozen Sunita string | brand asset |
| MODEL_DIR / DESC_TOKENIZER_DIR | /models/… | |
| WARMUP | 1 | 0 only for emulated local smoke tests |

## Run locally (fast dev loop, Mac)

```bash
MODEL_DIR=$PWD/models/indic-parler-tts DESC_TOKENIZER_DIR=$PWD/models/flan-t5-large \
  ../../tts-test/bin/python -m uvicorn app.main:app --port 8090
```

## Build / test / push

```bash
docker build --platform linux/amd64 -t vidya-tts:v2 .
docker run --platform linux/amd64 -p 8000:8000 -e WARMUP=0 vidya-tts:v2
# then: curl localhost:8000/readyz, POST /v1/tts (slow on Mac: emulated CPU)

docker tag vidya-tts:v2 vidyanxproduction.azurecr.io/vidya-tts:v2
az acr login -n vidyanxproduction
docker push vidyanxproduction.azurecr.io/vidya-tts:v2
az containerapp update -n vidya-tts -g vidyaNX-production \
  --image vidyanxproduction.azurecr.io/vidya-tts:v2
```

Azure probes: liveness `/healthz`, readiness `/readyz` (NOT /healthz — a loading
model must fail readiness only). Ingress: internal / IP-restricted to the
backend. Scale rule: HTTP concurrency 3, min 1 during school hours, max per
benchmark. One replica = pilot only (plan §9): it is a single point of failure.

## License

Model: ai4bharat/indic-parler-tts, Apache 2.0. Credit AI4Bharat in the app.
