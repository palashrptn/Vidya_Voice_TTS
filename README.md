# Vidya TTS

Self-hosted text-to-speech for Vidya (VidyaNX AI teacher) in Hindi, Marathi and
English. Production runs **Maya2-native, voice Charvi** on an Azure Container
Apps T4 GPU (`vidya-tts`, image `vidyanxproduction.azurecr.io/vidya-tts:v3-maya`).

```
vidya's-audio/
├── services/
│   ├── tts-maya/        PRODUCTION TTS container (FastAPI + Maya2, /v1/tts + /v1/tts/stream)
│   ├── tts-parler/      previous Indic Parler-TTS container (rollback, images v2 / v2.1)
│   │   ├── models/        Parler weights baked into that image
│   │   ├── legacy-node/   first Node/Express version (v1), not used
│   │   └── scripts/       local Parler test script
│   └── maya-bench/      benchmark container used to evaluate Maya2
├── backend/             Node.js module for the VidyaNX backend (cache, streaming, Redis/Blob)
├── docs/
│   ├── Vidya TTS — Low-Latency Voice Service Technical Spec.md
│   └── reports/         Parler report, backend handoff guide
├── samples/             generated audio from tests (parler/, maya/, backend-demos/)
└── tts-test/            local Python venv (leave in place: moving it breaks it)
```

## Common commands

Build and test the production image locally:

```bash
cd services/tts-maya
docker build --platform linux/amd64 -t vidya-tts:v3-maya .
./test-service.sh http://localhost:8010
```

Backend tests and benchmark:

```bash
cd backend
npm install
npm test                                   # offline pipeline tests
node test-stores.js                        # needs local Redis + Azurite
node benchmark.js https://vidya-tts.icyrock-9c3d5f26.southeastasia.azurecontainerapps.io
```

Pre-recording the lab voice (Chemistry, Physics, Maths, Biology) on a Mac:
see [tools/lab-audio/README.md](tools/lab-audio/README.md).

See each folder's README for details.
