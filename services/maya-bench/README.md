# Maya2-native T4 benchmark

Decides, with measured numbers, whether maya-research/maya2-native beats
indic-parler-tts on the same T4. Parler's measured baseline (2026-12-03):
RTF 0.76, p50 4.75s/sentence, no streaming.

## Open risks this benchmark answers

1. Does it RUN on a T4 at all? (bf16 backbone; T4/sm_75 has no native bf16;
   docs only benchmark H100/4090.) -> `/readyz` shows "ready" or the error.
2. Real T4 RTF and latency vs the H100 marketing numbers (0.13 RTF, 14ms TTFA).
3. Streaming time-to-first-audio on T4 (`/v1/ttfa`) — if this lands under
   ~500ms, the whole opener/bridge mechanism becomes unnecessary.
4. Voice quality for Vidya: default voice Jahnavi ("warm, friendly",
   trained hi+mr+en). Alternatives to audition: Vaidehi, Ahana, Malini,
   Charvi — change with env VOICE, no rebuild.

## Build & push (from this folder)

```bash
docker build --platform linux/amd64 -t maya-bench .
docker tag maya-bench vidyanxproduction.azurecr.io/maya-bench:v1
az acr login -n vidyanxproduction
docker push vidyanxproduction.azurecr.io/maya-bench:v1
```

Image is small-ish (~8 GB, mostly torch cu128). Weights (~6-8 GB) download
from Hugging Face on FIRST startup — first boot takes several minutes and
needs outbound internet (no HF token required; repos are public).

## Deploy as a SEPARATE app (leave vidya-tts untouched)

```bash
az containerapp create -n maya-bench -g vidyaNX-production \
  --environment <same-env-as-vidya-tts> --workload-profile-name <gpu-t4-profile> \
  --image vidyanxproduction.azurecr.io/maya-bench:v1 \
  --registry-server vidyanxproduction.azurecr.io \
  --target-port 8000 --ingress external \
  --min-replicas 1 --max-replicas 1 --cpu 8 --memory 56Gi
```

Watch startup (downloads, load, warm-up, or the T4 incompatibility error):

```bash
az containerapp logs show -n maya-bench -g vidyaNX-production --follow --tail 50
curl https://<maya-bench-url>/readyz
```

## Benchmark (identical harness to Parler's run)

```bash
node ../../backend/benchmark.js https://<maya-bench-url>     # RTF, p50/p95
```

Streaming TTFA (the Maya-only metric):

```bash
curl -s -X POST https://<maya-bench-url>/v1/ttfa -H "Content-Type: application/json" \
  -d '{"text":"नमस्ते! मैं विद्या हूँ। आज हम विज्ञान सीखेंगे।","language":"hindi"}'
# -> {"ttfa_ms": ..., "total_seconds": ..., "audio_seconds": ..., "rtf": ...}
```

Listen to the voice candidates:

```bash
for v in Jahnavi Vaidehi Ahana Malini Charvi; do
  az containerapp update -n maya-bench -g vidyaNX-production --set-env-vars VOICE=$v
  # wait for /readyz, then:
  curl -s -X POST https://<url>/v1/tts -H "Content-Type: application/json" \
    -d '{"text":"शाबाश! बहुत अच्छा काम किया। अब अगला सवाल सुनो।","language":"hindi"}' \
    -o maya_$v.mp3
done
```

## After the benchmark

Delete the app so the T4 stops billing:

```bash
az containerapp delete -n maya-bench -g vidyaNX-production --yes
```

Decision rule: if T4 RTF < ~0.5 OR streaming TTFA < ~500ms, and a voice passes
the listening test, Maya2 materially beats Parler and a migration plan
(new MODEL_VERSION => clean cache namespace) is worth writing. If it fails to
load on T4 (bf16/sm_75), the H100 route (~224 streams/GPU) is the only Maya
path — different cost math.
