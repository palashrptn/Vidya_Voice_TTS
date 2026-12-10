# Vidya TTS — backend orchestration module

Drop-in for the VidyaNX Node.js backend. The backend decides **what** to
generate; the TTS container (`../services/tts-maya/`, Maya2, voice Charvi)
decides **how**.

## Files

- `tts-pipeline.js` — sentence splitting, cache keys (text | voice | language
  | model version | format), cache lookup, streaming, complete-clip delivery,
  priority dispatch, in-flight dedup, write-through, identity checks.
- `stores.js` — cache adapters: `layered(redisStore(...), blobStore(...))`,
  `diskStore(dir)` for local use.
- `prerender.js` — fills the cache with fixed content (incremental).
- `test-pipeline.js` — offline test suite (`node test-pipeline.js`).
- `benchmark.js` / `demo.js` — measurement against a live service.
- `openers.js` — optional pre-rendered openers. Not needed with Maya streaming.

## Recommended: stream the answer

```js
const { streamAnswer } = require("./tts-pipeline");
const { layered, redisStore, blobStore } = require("./stores");

const cache = layered(
  redisStore({ url: process.env.REDIS_URL }),
  blobStore({ connectionString: process.env.AZURE_STORAGE_CS }),
);

app.post("/vidya/speak", async (req, res) => {
  res.setHeader("Content-Type", "audio/mpeg");
  const failed = [];
  for await (const part of streamAnswer(req.body.answer, { language: req.body.language, cache })) {
    if (part.error) failed.push(part.sequence);   // app shows these sentences as text
    else res.write(part.chunk);                    // one continuous MP3 stream
  }
  res.end();
});
```

New sentences start playing ~100–250 ms after the request; cached ones
immediately. Generation runs ~2x faster than playback, so there are no
mid-answer gaps. Complete clips are written to Redis/Blob as they finish;
truncated streams are never cached.

Alternative for CDN-URL delivery: `synthesizeAnswerManifest()` returns
`{request_id, model_version, sentences:[{sequence, status, audio_url, duration_ms}]}`.

## Configuration

| Env | Default | |
|---|---|---|
| TTS_BASE_URL | the deployed vidya-tts app | service root (`TTS_URL` still accepted) |
| TTS_VOICE | Charvi | must be a built-in Maya voice |
| TTS_MODEL_VERSION | maya2-native-1.0 | must match the container |
| TTS_TAIL_CONCURRENCY | 3 | Maya batches concurrent requests |

Voice and model version are sent/checked on every request: if the container
answers with a different voice or model, the audio is rejected and nothing is
cached (a misconfiguration surfaces instead of silently poisoning the cache).

After switching from Parler, re-run `node prerender.js` so fixed content is
regenerated in Charvi's voice under the new keys.

Client rules: play in order, show `failed` sentences as text, never block the
lesson on audio.
