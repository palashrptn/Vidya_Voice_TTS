#!/usr/bin/env bash
# Vidya TTS (Maya2) service test suite.
#   ./test-service.sh http://localhost:8010            # local
#   ./test-service.sh https://<your-app>.azurecontainerapps.io
# MOCK=1 additionally runs the mid-stream failure test (stand-in engine only).
# OVERLOAD=1 runs the 429 test (needs a server started with tight limits:
#   INFERENCE_CONCURRENCY=1 MAX_PENDING=1).

B="${1:-http://localhost:8010}"
B="${B%/}"
TMP="$(mktemp -d)"
pass=0; fail=0
t() { if [ "$2" = "$3" ]; then echo "PASS  $1"; pass=$((pass+1)); else echo "FAIL  $1 (want $2 got $3)"; fail=$((fail+1)); fi; }
post() { curl -s -H "Content-Type: application/json" -X POST "$B$1" -d "$2" "${@:3}"; }
clean_mp3() { ffmpeg -v error -i "$1" -f null - 2>&1 | grep -q . && echo bad || echo ok; }

echo "Testing $B"
t "healthz 200" 200 "$(curl -s -o /dev/null -w '%{http_code}' "$B/healthz")"
r="$(curl -s "$B/readyz")"; echo "      readyz: $r"
t "readyz ready" yes "$(echo "$r" | grep -q '"ready"' && echo yes || echo no)"

for L in hindi marathi english; do
  c=$(post /v1/tts "{\"text\":\"नमस्ते, यह परीक्षण है।\",\"language\":\"$L\"}" -D "$TMP/h.txt" -o "$TMP/c_$L.mp3" -w '%{http_code}')
  t "/v1/tts $L 200" 200 "$c"
  t "/v1/tts $L decodes cleanly" ok "$(clean_mp3 "$TMP/c_$L.mp3")"
done
t "X-Voice header present" yes "$(grep -qi '^x-voice:' "$TMP/h.txt" && echo yes || echo no)"
t "X-Model-Version header present" yes "$(grep -qi '^x-model-version:' "$TMP/h.txt" && echo yes || echo no)"
t "timing headers" yes "$(grep -qi x-generation-seconds "$TMP/h.txt" && grep -qi x-audio-seconds "$TMP/h.txt" && echo yes || echo no)"
post /v1/tts '{"text":"Hello","language":"en","format":"wav"}' -o "$TMP/c.wav"
t "wav format" wav "$(ffprobe -v error -show_entries format=format_name -of csv=p=0 "$TMP/c.wav")"
t "per-request voice override" Jahnavi "$(post /v1/tts '{"text":"Hello","language":"en","voice":"Jahnavi"}' -D - -o /dev/null | grep -i '^x-voice' | tr -d '\r' | awk '{print $2}')"
t "legacy /api/tts alias" 200 "$(post /api/tts '{"text":"Hello","language":"english"}' -o /dev/null -w '%{http_code}')"

t "400 empty text" 400 "$(post /v1/tts '{"text":" "}' -o /dev/null -w '%{http_code}')"
t "400 unknown language" 400 "$(post /v1/tts '{"text":"x","language":"tamil"}' -o /dev/null -w '%{http_code}')"
t "400 unknown voice" 400 "$(post /v1/tts '{"text":"x","voice":"Nobody"}' -o /dev/null -w '%{http_code}')"
t "413 over 800 chars" 413 "$(post /v1/tts "{\"text\":\"$(printf 'a%.0s' {1..801})\"}" -o /dev/null -w '%{http_code}')"
t "400 bad format" 400 "$(post /v1/tts '{"text":"x","format":"ogg"}' -o /dev/null -w '%{http_code}')"

c=$(post /v1/tts/stream '{"text":"नमस्ते! मैं विद्या हूँ। आज हम विज्ञान सीखेंगे।","language":"hindi"}' -o "$TMP/s.mp3" -w '%{http_code}')
t "stream 200" 200 "$c"
t "streamed mp3 decodes cleanly" ok "$(clean_mp3 "$TMP/s.mp3")"
dur=$(ffprobe -v error -show_entries format=duration -of csv=p=0 "$TMP/s.mp3")
t "streamed audio has length (>1s)" yes "$(awk -v d="$dur" 'BEGIN{print (d>1.0)?"yes":"no"}')"
echo "      streamed duration: ${dur}s"
cat "$TMP/c_hindi.mp3" "$TMP/s.mp3" "$TMP/c_english.mp3" > "$TMP/joined.mp3"
t "clip + stream + clip concatenate into one clean MP3" ok "$(clean_mp3 "$TMP/joined.mp3")"

# first AUDIO byte (not headers): read the body with node and time the first chunk
ttfa=$(node -e '
const t0 = Date.now();
fetch(process.argv[1] + "/v1/tts/stream", { method: "POST", headers: { "Content-Type": "application/json" },
  body: JSON.stringify({ text: "आज हम पानी के चक्र के बारे में सीखेंगे।", language: "hindi" }) })
.then(async r => { for await (const c of r.body) { if (c.length) { console.log(Date.now() - t0); process.exit(0); } } });
' "$B")
echo "      first audio byte after ${ttfa} ms"
t "first audio < 1000 ms" yes "$([ -n "$ttfa" ] && [ "$ttfa" -lt 1000 ] && echo yes || echo no)"

LONG="$(printf 'यह एक बहुत लंबा वाक्य है जो धीरे धीरे बनता है। %.0s' {1..8})"
post /v1/tts/stream "{\"text\":\"$LONG\",\"language\":\"hindi\"}" -m 1 -o /dev/null
sleep 1
t "client hang-up releases the GPU slot" yes "$(curl -s "$B/metrics" | grep -q '"in_service_now":0' && echo yes || echo no)"

if [ "$MOCK" = 1 ]; then
  post /v1/tts/stream '{"text":"FAILME this sentence breaks partway through generation.","language":"en"}' -o /dev/null; ec=$?
  t "mid-stream failure aborts the connection (curl exit != 0)" yes "$([ $ec -ne 0 ] && echo yes || echo no)"
fi

if [ "$OVERLOAD" = 1 ]; then
  for k in 1 2 3 4; do post /v1/tts/stream "{\"text\":\"$LONG\",\"language\":\"hindi\"}" -m 8 -o /dev/null -w '%{http_code}\n' > "$TMP/o$k" & done
  wait
  t "overload: requests beyond capacity get 429" yes "$(cat "$TMP"/o* | grep -q 429 && echo yes || echo no)"
  echo "      status codes: $(cat "$TMP"/o* | sort | uniq -c | tr '\n' ' ')"
fi

m=$(curl -s "$B/metrics")
t "metrics: avg_ttfa_ms reported" yes "$(echo "$m" | grep -q '"avg_ttfa_ms":[0-9]' && echo yes || echo no)"
sleep 1
t "metrics: no GPU slot leaked" yes "$(curl -s "$B/metrics" | grep -q '"in_service_now":0' && echo yes || echo no)"
echo "      metrics: $(curl -s "$B/metrics" | head -c 400)"
rm -rf "$TMP"
echo "=== $pass passed, $fail failed"
[ "$fail" = 0 ]
