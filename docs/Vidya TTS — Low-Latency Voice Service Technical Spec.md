# Vidya TTS — Low-Latency Voice Service: Technical Spec

Dec 2, 2026 · @Palash Tinkhede

## Goals and latency targets

The service gives Vidya a self-hosted voice (Hindi, Marathi, Indian English) for 1 lakh students at \~1/10th the cost of the Azure voice API, without students noticing a speed difference.

| Target | Value |
| --- | --- |
| Cached sentence → audio playing | < 200 ms |
| New answer → first sound (warm replica) | ≤ 2.5 s |
| Mid-answer gaps | None — later sentences generate during playback |
| Cold start reaching a student | Never (warm replica during school hours) |
| Max text per request | 800 characters |

Engine: [ai4bharat/indic-parler-tts](https://huggingface.co/ai4bharat/indic-parler-tts) (Apache 2.0, commercial use allowed), run in our own Azure container — no per-character fees.

## Architecture

&#91;embedded content: request flow · cache-first, GPU only on miss\]

The backend splits each answer into sentences and checks the cache per sentence; only uncached sentences reach the GPU, and everything generated is written back so it is never generated twice. Audio returns to the app in sentence order while later sentences are still generating.

## TTS container service (built)

A stateless FastAPI service in Docker: text in, audio out. It holds no cache, no limits logic beyond the char cap — the backend owns those.

**API contract**

| Endpoint | Request | Response |
| --- | --- | --- |
| POST /api/tts | `{text ≤800 chars, language: hindi\|marathi\|english, format: mp3 (default)\|wav, voice_description?: override}` | audio/mpeg (or audio/wav) bytes + headers `X-Audio-Seconds`, `X-Generation-Seconds`, `Cache-Control: max-age=86400` |
| GET /healthz | — | `{status, device}` — use as liveness/readiness probe |

**Latency optimizations already in the image**

| Optimization | Effect |
| --- | --- |
| fp16 weights on GPU | \~2x memory/speed vs fp32; model fits T4 16 GB easily |
| SDPA attention (`attn_implementation="sdpa"`) | Faster attention path; Flash-Attention is NOT supported on T4 (Turing) — do not attempt |
| Warm-up generation at startup | Synthesizes a dummy line before serving, so a fresh replica's first real request runs at full speed |
| MP3 output (ffmpeg, 64 kbps mono, `MP3_BITRATE` env) | \~10x smaller payload than WAV; saves 1–2 s transfer on slow school links |
| Model baked into image + `HF_HUB_OFFLINE=1`, `TRANSFORMERS_OFFLINE=1` | Zero runtime dependency on Hugging Face; no token in production |

Image contents: `pytorch/pytorch:2.4.0-cuda12.1-cudnn9-runtime` base (linux/amd64) + git + ffmpeg + parler-tts + `protobuf>=5.27` (required by the tokenizer) + model weights at `/models/indic-parler-tts` and `/models/flan-t5-large`. Image ≈ 38 GB uncompressed.

## Azure deployment configuration

Host on Azure Container Apps with a serverless GPU. These settings are load-bearing for latency — change them only with a benchmark in hand.

| Setting | Value | Why |
| --- | --- | --- |
| Workload profile | Consumption-GPU-NC8as-T4 (1× T4 16 GB, up to 8 vCPU, 56 GiB) | Dedicated GPU per replica, per-second billing (\~$0.00009/s), scale to zero |
| Registry | vidyanxproduction.azurecr.io/vidya-tts | Existing ACR |
| Ingress | Port 8000, restricted to backend only (VNet or IP allowlist) | Students must never reach the GPU directly |
| Min replicas | 1 during school hours (confirmed: 08:00–14:00 IST, school days); 0 otherwise | Kills cold starts for students; GPU idles cost \~₹29/hr |
| Max replicas | 15 | Covers peak bursts; revisit after benchmark |
| Scale rule | HTTP concurrency ≈ 3 per replica | One T4 runs \~2–4 generations at once before slowing |
| Probes | /healthz for liveness + readiness | Warm-up runs before readiness, so Azure never routes to a cold replica |

**Cold start warning:** the 38 GB image means a scale-from-zero start can take minutes (image pull + model load). Mitigations, in order: (1) min-replica schedule above — mandatory; (2) later, mount `/models` from Azure Files instead of baking into the image, cutting pulls to \~1 minute.

Schedule the min-replica flip with two scheduled jobs (`az containerapp update --min-replicas 1|0`) or an Azure Automation runbook.

## Backend sentence pipeline (to build, in VidyaNX backend)

This is the single biggest latency win: students hear the first sentence while the rest is still generating. Never send a full answer to TTS as one request.

Flow per Vidya answer:

1. Split the answer text at sentence boundaries: `। ! ? .` (keep abbreviations intact; a sentence over 800 chars splits at the nearest comma).
2. For each sentence compute the cache key (next section) and look it up: Redis → CDN/Blob.
3. Fire all cache misses to the TTS container **in parallel** (one request per sentence).
4. Stream audio chunks to the app **in original order** as each becomes available (ordered queue; a later sentence finishing early waits for its turn).
5. Write every newly generated MP3 to Blob and Redis (write-through) before or while delivering it.

Client-side rules:

- Buffer **one sentence ahead** before starting playback.
- If sentence n+1 is not ready when n finishes, insert a \~300 ms silent pause (reads as a teacher pausing) — never cut or overlap audio.
- Keep a small on-device cache of played sentences (LRU, \~50 MB) so replays and common lines are free and offline.

Failure handling: a failed sentence request retries once with backoff (429s at peak usually resolve in seconds); on second failure, skip voice for that sentence and show text — never block the lesson on audio.

## Caching — three layers

Caching is a cost AND latency feature: a cached sentence costs ₹0 and plays in <200 ms. Expected hit rate ≥40% fleet-wide on day one, rising as the cache fills.

| Layer | Store | Scope | Size | Serves in |
| --- | --- | --- | --- | --- |
| 1. Device | App-local LRU | That student's played lines | \~50 MB | \~0 ms, works offline |
| 2. Hot | Azure Cache for Redis | Fleet-wide, recent/popular sentences | 5–10 GB | \~5–20 ms |
| 3. Permanent | Blob Storage + CDN (India edge) | Every sentence ever generated | \~250–400 GB/month growth ceiling | \~50–150 ms |

**Cache key** (identical everywhere): `sha256(sentence_text + "|" + voice_description + "|" + language + "|" + format)`. The voice description is part of the key — changing the voice invalidates nothing, it simply creates a new namespace, so old audio is never served with a new voice.

Write-through: every TTS generation is written to Blob (and Redis) by the backend as it is delivered. Blob path convention: `tts/{first2 of hash}/{hash}.mp3` for even distribution.

No TTL on Blob (storage is cheap, regeneration is not); Redis evicts LRU automatically.

## Guardrails, limits and security (enforced in backend)

The TTS container is deliberately dumb; all identity-based limits live in the VidyaNX backend where the student is known.

| Limit | Value | Enforced by |
| --- | --- | --- |
| Max chars per request | 800 | Container (`MAX_CHARS`) AND backend DTO |
| Per student per minute | 30 new lines | Backend rate limiter |
| Per student per day | 1,500 chars | Backend counter (Redis INCR) |
| Per student per month | 25,000 chars | Backend counter |
| Fleet per month | Alert + throttle at 100 crore chars | Backend aggregate counter + Azure Cost Management budget alert |

Security rules:

- Container ingress accepts traffic only from the backend (VNet integration or IP allowlist). No key or endpoint ever ships in the student app.
- The Hugging Face token is used once at build time on a developer machine; it never exists in the image, the registry, or Azure.
- Disclose in the app that Vidya's voice is AI-generated (provider usage-policy norm and good practice).

## Pre-rendering batch job

Content identical for every student must never touch the live path. A one-time (then incremental) batch job renders it straight into Blob/CDN using the same cache keys, so the pipeline finds it as ordinary cache hits.

Scope:

- All lab tutorial narration (\~55 lakh chars one-time; ≈₹10–15k of GPU time)
- Top repeated lines: greetings, praise, corrections, transitions per subject and grade
- Re-run incrementally whenever lesson content changes (key change = new audio automatically)

Implementation: a script that walks the content database, splits into sentences with the SAME splitter as the live pipeline, skips keys already in Blob, and runs against the same container (scale it up temporarily, run off-peak).

## Expected latency and benchmark plan

Estimates pending the T4 benchmark — treat as targets, replace with measured values.

| Scenario | Student hears Vidya in |
| --- | --- |
| Cached sentence (any layer) | 50–200 ms |
| New answer, first sentence, warm replica | \~1–2.5 s |
| Remaining sentences of a long answer | 0 added (generate during playback) |
| Scale-from-zero cold start | Minutes — must never reach a student (min-replica schedule) |

Per-request generation on a warm T4 (estimates): short line (\~3 s audio) 0.5–1.5 s; one sentence (\~10 s audio) 1.5–4 s; unsplit 600-char answer 4–10 s — which is why unsplit requests are banned from the live path.

**Benchmark procedure (do before wiring into VidyaNX):**

1. Deploy, set min-replicas 1, wait for warm-up in logs.
2. Fire \~50 real Vidya sentences (mix of Hindi, Marathi, English-mixed; short and long).
3. Collect the `X-Audio-Seconds` / `X-Generation-Seconds` response headers.
4. Compute real-time factor RTF = audio\_s ÷ generation\_s per request.

**Acceptance criteria:** p95 first-sentence generation ≤ 2.5 s; fleet RTF ≥ 5× (else revisit concurrency/replica math); cached path ≤ 200 ms from backend. If quality or speed fails the student pilot, fallback is a commercial API (Sarvam ≈ ₹4 lakh/month) behind the same backend contract — no rebuild.

## Voice configuration (frozen)

Vidya's voice is defined entirely by a text description passed to the model. The exact string IS the voice: it is part of every cache key, and students will recognize it — treat it as a brand asset. Never change it after launch without a deliberate migration.

Frozen description (same for all three languages; speaker: Sunita):

```markdown
Sunita, a young Indian woman, speaks in a bright, warm and cheerful voice with a slightly high pitch, like an enthusiastic young teacher talking to children. She speaks slightly fast, clearly and expressively, with very clear audio and no background noise.
```

Container environment variables:

| Variable | Value |
| --- | --- |
| VOICE\_HINDI / VOICE\_MARATHI / VOICE\_ENGLISH | The frozen string above |
| MAX\_CHARS | 800 |
| MP3\_BITRATE | 64k |
| MODEL\_DIR / DESC\_TOKENIZER\_DIR | /models/indic-parler-tts, /models/flan-t5-large |
| HF\_HUB\_OFFLINE / TRANSFORMERS\_OFFLINE | 1 (set in image) |

Per-request `voice_description` override exists for testing only — the backend must not expose it to clients.
