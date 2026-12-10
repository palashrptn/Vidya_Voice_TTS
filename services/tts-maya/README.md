# Vidya TTS — Maya2-native service (production)

Replaces the Parler-TTS service (`../tts-parler/`, kept as rollback).
Same contract as before plus live streaming. Engine: maya-research/maya2-native,
voice **Charvi**, weights baked into the image, fully offline at runtime.

Measured on the Azure T4 (2026-12-03): 2.03x real-time, p50 1.66 s per
sentence, first-sentence p95 2.25 s, streaming first audio ~105 ms,
3 concurrent requests batched with no throughput loss.

```
services/tts-maya/
├── app/
│   ├── main.py      FastAPI: /v1/tts, /v1/tts/stream, /healthz, /readyz, /metrics, admission
│   ├── engine.py    load once (offline), warm-up of every path, generate()/stream()
│   ├── audio.py     WAV/MP3 encoding; low-latency streaming MP3 encoder
│   └── schemas.py
├── Dockerfile       bakes engine code (pinned) + weights (pinned revision)
└── test-service.sh  end-to-end test suite (run against local or Azure)
```

## API

| Endpoint | Purpose |
|---|---|
| `POST /v1/tts` | `{text ≤800, language: hindi\|marathi\|english, format: mp3\|wav, voice?}` → complete clip + `X-Audio-Seconds`, `X-Generation-Seconds` |
| `POST /v1/tts/stream` | same body → `audio/mpeg` streamed while generating (first audio ~100–250 ms) |
| `GET /healthz` | liveness (200 while loading) |
| `GET /readyz` | readiness: 200 only after load + warm-up |
| `GET /metrics` | counters, live RTF, average first-audio ms. Keep internal. |

Every audio response carries `X-Model-Version` and `X-Voice`; the backend
refuses to cache audio whose identity doesn't match its cache key.
`/api/tts` remains as a legacy alias. Parler's `voice_description` field is
accepted and ignored.

A stream that fails mid-way aborts the connection (no clean end), so the
backend never caches a truncated clip. A client that disconnects stops
generation within ~200 ms and frees the GPU slot.

## Environment

| Variable | Default | |
|---|---|---|
| VOICE | Charvi | brand asset: part of every cache key |
| MODEL_VERSION | maya2-native-1.0 | must match backend `TTS_MODEL_VERSION` |
| MAX_SEATS | 4 | concurrent generations batched on the GPU (~8.5 GB VRAM) |
| INFERENCE_CONCURRENCY | = MAX_SEATS | admitted at once |
| MAX_PENDING | 8 | waiting beyond that → 429 |
| MAX_CHARS | 800 | |
| MP3_BITRATE | 64k | |
| WARMUP | 1 | |

## Build / push / deploy

```bash
docker build --platform linux/amd64 -t vidya-tts:v3-maya .        # ~9 GB
docker tag vidya-tts:v3-maya vidyanxproduction.azurecr.io/vidya-tts:v3-maya
az acr login -n vidyanxproduction
docker push vidyanxproduction.azurecr.io/vidya-tts:v3-maya
az containerapp update -n vidya-tts -g vidyaNX-production \
  --image vidyanxproduction.azurecr.io/vidya-tts:v3-maya
```

Scale rule: HTTP concurrent requests **3–4** per replica (Maya batches; Parler
needed 1). Probes: liveness `/healthz`, readiness `/readyz`. Memory: give the
app its full allocation (the load needs well over 8 GB of RAM).

Rollback: `--image vidyanxproduction.azurecr.io/vidya-tts:v2.1` (Parler). The
backend's cache keys differ per model, so no cached audio is ever mixed.

## Test

```bash
./test-service.sh https://vidya-tts.icyrock-9c3d5f26.southeastasia.azurecontainerapps.io
node ../../backend/benchmark.js https://vidya-tts.icyrock-9c3d5f26.southeastasia.azurecontainerapps.io
```

## License

Engine and weights: Apache-2.0 (Maya Research). Upstream: Qwen3 (Apache-2.0),
Kyutai Mimi codec (CC-BY-4.0, attribution required), SpeechBrain ECAPA
(Apache-2.0). Credit them in the app's about/credits page, and disclose that
Vidya's voice is AI-generated.
