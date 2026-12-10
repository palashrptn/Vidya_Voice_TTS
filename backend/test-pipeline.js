// Offline test suite for tts-pipeline.js (no network: fetch is mocked).
// Run: node test-pipeline.js

"use strict";

const p = require("./tts-pipeline");

let pass = 0, fail = 0;
const t = (name, cond, extra = "") => {
  console.log(`${cond ? "PASS" : "FAIL"}  ${name}${extra ? "  " + extra : ""}`);
  cond ? pass++ : fail++;
};

const okHeaders = (extra = {}) => ({
  "x-model-version": p.MODEL_VERSION, "x-voice": p.VOICE,
  "x-audio-seconds": "2.0", "x-generation-seconds": "1.0", ...extra,
});

// A streaming body that emits `chunks`, then either ends or errors.
function streamBody(chunks, { failAfter = false, delayMs = 20 } = {}) {
  let i = 0;
  return new ReadableStream({
    async pull(ctrl) {
      await new Promise(r => setTimeout(r, delayMs));
      if (i < chunks.length) return ctrl.enqueue(new Uint8Array(chunks[i++]));
      if (failAfter) return ctrl.error(new Error("terminated"));
      ctrl.close();
    },
  });
}

let fetchLog = [];
function mockFetch(handler) {
  fetchLog = [];
  global.fetch = async (url, init) => {
    const body = JSON.parse(init.body);
    fetchLog.push({ url, body });
    return handler(url, body);
  };
}

(async () => {
  // ---- config -------------------------------------------------------------
  t("default voice is Charvi", p.VOICE === "Charvi");
  t("model version is maya2", p.MODEL_VERSION.startsWith("maya2-native"));
  t("stream URL derived from base", p.STREAM_URL.endsWith("/v1/tts/stream") && p.TTS_URL.endsWith("/v1/tts"));
  t("cache key changes with voice",
    p.cacheKey("abc", "hindi", "mp3", "Charvi") !== p.cacheKey("abc", "hindi", "mp3", "Jahnavi"));
  t("cache key changes with model",
    p.cacheKey("abc", "hindi", "mp3", "Charvi", "maya2-native-1.0") !==
    p.cacheKey("abc", "hindi", "mp3", "Charvi", "indic-parler-tts-v1"));

  // ---- complete-clip path sends voice + checks identity --------------------
  mockFetch(() => new Response(Buffer.from("MP3DATA"), { headers: okHeaders() }));
  let parts = [];
  for await (const x of p.synthesizeAnswer("Clip path sentence one. Clip path two.", { cache: p.memoryCache() })) parts.push(x);
  t("clip path: every request sends voice=Charvi", fetchLog.length === 2 && fetchLog.every(f => f.body.voice === "Charvi"));
  t("clip path: audio delivered in order", parts.map(x => x.index).join(",") === "0,1" && parts.every(x => x.audio));

  mockFetch(() => new Response(Buffer.from("X"), { headers: okHeaders({ "x-voice": "Jahnavi" }) }));
  const mm = p.memoryCache();
  parts = [];
  for await (const x of p.synthesizeAnswer("Wrong voice sentence.", { cache: mm })) parts.push(x);
  t("identity mismatch -> no audio, error reported", parts[0].audio === null && /identity mismatch/.test(parts[0].error));
  t("identity mismatch -> nothing cached", (await mm.get(p.cacheKey("Wrong voice sentence.", "hindi"))) === null);

  // ---- streaming: live chunks, then cached --------------------------------
  const cache = p.memoryCache();
  mockFetch((url) => {
    if (!url.endsWith("/v1/tts/stream")) throw new Error("expected stream URL, got " + url);
    return new Response(streamBody([[1, 2], [3, 4], [5, 6]]), { headers: okHeaders() });
  });
  const t0 = Date.now();
  let firstAt = null, got = [];
  for await (const c of p.streamSentence("Streaming test sentence.", { cache })) {
    if (firstAt === null) firstAt = Date.now() - t0;
    got.push(...c);
  }
  t("stream: chunks arrive incrementally (first before whole)", firstAt < 50, `first chunk at ${firstAt} ms`);
  t("stream: all bytes delivered", got.join(",") === "1,2,3,4,5,6");
  await new Promise(r => setTimeout(r, 10));
  const stored = await cache.get(p.cacheKey("Streaming test sentence.", "hindi"));
  t("stream: complete clip written to cache", stored && [...stored].join(",") === "1,2,3,4,5,6");

  mockFetch(() => { throw new Error("must not call TTS on a cache hit"); });
  got = [];
  for await (const c of p.streamSentence("Streaming test sentence.", { cache })) got.push(...c);
  t("stream: second request served from cache, no TTS call", got.join(",") === "1,2,3,4,5,6");

  // ---- streaming: truncated stream is never cached -------------------------
  const c2 = p.memoryCache();
  mockFetch(() => new Response(streamBody([[9, 9]], { failAfter: true }), { headers: okHeaders() }));
  let threw = false;
  try { for await (const _ of p.streamSentence("Truncated sentence.", { cache: c2 })) {} } catch { threw = true; }
  await new Promise(r => setTimeout(r, 10));
  t("truncated stream -> error surfaces", threw);
  t("truncated stream -> NOT cached", (await c2.get(p.cacheKey("Truncated sentence.", "hindi"))) === null);

  // ---- streamAnswer: ordered, mixes cache hits + live, survives failures ---
  const c3 = p.memoryCache();
  await c3.set(p.cacheKey("नमस्ते!", "hindi"), Buffer.from([7]));
  let call = 0;
  mockFetch((url, body) => {
    call++;
    if (body.text.startsWith("Fails")) return new Response("busy", { status: 500 });
    return new Response(streamBody([[call], [call]]), { headers: okHeaders() });
  });
  const seq = [];
  for await (const x of p.streamAnswer("नमस्ते! Live one. Fails here. Live two.", { language: "hindi", cache: c3 })) {
    seq.push(x.error ? `${x.sequence}:ERR` : `${x.sequence}`);
  }
  const order = [...new Set(seq)].join(" ");
  t("streamAnswer: sentences in order, failure skipped not fatal", order === "0 1 2:ERR 3", order);
  t("streamAnswer: cached first sentence made no TTS call", !fetchLog.some(f => f.body.text === "नमस्ते!"));

  // ---- 429 is retried once -------------------------------------------------
  let n = 0;
  mockFetch(() => (++n === 1)
    ? new Response("busy", { status: 429 })
    : new Response(streamBody([[1]]), { headers: okHeaders() }));
  got = [];
  for await (const c of p.streamSentence("Retry me please.", { cache: p.memoryCache() })) got.push(...c);
  t("429 retried once then succeeds", n === 2 && got.length === 1);

  console.log(`\n=== ${pass} passed, ${fail} failed`);
  process.exit(fail ? 1 : 0);
})();
