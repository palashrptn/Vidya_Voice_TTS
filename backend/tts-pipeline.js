// Vidya TTS sentence pipeline — drop-in module for the VidyaNX backend.
// Engine: Maya2-native (voice Charvi), behind the Vidya TTS container.
//
// Never send a full answer to TTS as one request: split into sentences, check
// the cache per sentence, generate only misses, deliver in original order,
// write every new MP3 back to the cache.
//
// Two ways to deliver:
//   1. streamAnswer(text, opts)  — RECOMMENDED. One continuous MP3 stream;
//      first audio ~100 ms after a cache miss. Pipe chunks into the response.
//   2. synthesizeAnswer / synthesizeAnswerManifest — complete clips per
//      sentence (for CDN-URL delivery or clients that can't play a stream).
//
// Plug in real stores by passing { cache } — any object with
//   get(key) -> Buffer|null   and   set(key, Buffer) -> void
// (Redis first, Blob behind it). Default is an in-memory LRU for testing.

"use strict";

const crypto = require("crypto");

// TTS_BASE_URL: the TTS service root. TTS_URL (full /v1/tts URL) is still
// honored for older configs.
const TTS_BASE_URL = (process.env.TTS_BASE_URL ||
  (process.env.TTS_URL || "").replace(/\/(v1|api)\/tts\/?$/, "") ||
  "https://vidya-tts.icyrock-9c3d5f26.southeastasia.azurecontainerapps.io").replace(/\/$/, "");
const TTS_URL = TTS_BASE_URL + "/v1/tts";
const STREAM_URL = TTS_BASE_URL + "/v1/tts/stream";
const MAX_CHARS = 800;
// Part of every cache key: a model or voice change must never reuse old audio.
// Must equal the container's MODEL_VERSION env; responses are checked against it.
const MODEL_VERSION = process.env.TTS_MODEL_VERSION || "maya2-native-1.0";

// Vidya's voice: a Maya2 built-in voice name. Sent with every request (so the
// container's default can't silently differ) and part of every cache key.
// Treat it as a brand asset: changing it re-voices everything.
const VOICE = process.env.TTS_VOICE || "Charvi";

// ---------------------------------------------------------- sentence split --

// Split at sentence boundaries: । (danda) ! ? . — keep common abbreviations
// intact; a sentence over MAX_CHARS splits at the nearest comma.
const ABBREVIATIONS = /\b(Dr|Mr|Mrs|Ms|Prof|Sr|Jr|St|vs|etc|e\.g|i\.e|No|Fig)\.$/i;

function splitSentences(text) {
  const parts = [];
  let current = "";
  for (const chunk of text.split(/(?<=[।!?.])\s+/)) {
    const candidate = current ? current + " " + chunk : chunk;
    // glue back if the "sentence" ended on an abbreviation or is tiny
    if (ABBREVIATIONS.test(candidate.trim()) || /^[0-9]+\.$/.test(chunk.trim())) {
      current = candidate;
      continue;
    }
    current = "";
    parts.push(candidate.trim());
  }
  if (current.trim()) parts.push(current.trim());

  // enforce the 800-char cap: split oversized sentences at the nearest comma
  const out = [];
  for (const s of parts) {
    if (s.length <= MAX_CHARS) { out.push(s); continue; }
    let rest = s;
    while (rest.length > MAX_CHARS) {
      const cut = rest.lastIndexOf(",", MAX_CHARS);
      const at = cut > 0 ? cut + 1 : MAX_CHARS;
      out.push(rest.slice(0, at).trim());
      rest = rest.slice(at).trim();
    }
    if (rest) out.push(rest);
  }
  return out.filter(Boolean);
}

// -------------------------------------------------------------- cache key --

// Conservative normalization: trim + collapse runs of whitespace. Never strip
// punctuation or accents — they change pronunciation.
function normalizeText(s) {
  return s.trim().replace(/\s+/g, " ");
}

// Identical everywhere: sha256(text|voice|language|modelVersion|format)
function cacheKey(sentence, language, format = "mp3", voice = VOICE,
                  modelVersion = MODEL_VERSION) {
  return crypto.createHash("sha256")
    .update(`${normalizeText(sentence)}|${voice}|${language}|${modelVersion}|${format}`)
    .digest("hex");
}

// Blob path convention for the permanent layer
function blobPath(key) {
  return `tts/${key.slice(0, 2)}/${key}.mp3`;
}

// ------------------------------------------------------- default test cache --

function memoryCache(maxBytes = 200 * 1024 * 1024) {
  const map = new Map();
  let bytes = 0;
  return {
    async get(key) {
      const v = map.get(key);
      if (v) { map.delete(key); map.set(key, v); } // LRU bump
      return v || null;
    },
    async set(key, buf) {
      if (map.has(key)) { bytes -= map.get(key).length; map.delete(key); }
      map.set(key, buf);
      bytes += buf.length;
      while (bytes > maxBytes && map.size) {
        const [k, v] = map.entries().next().value;
        map.delete(k); bytes -= v.length;
      }
    },
  };
}

// --------------------------------------------------- shared priority queue --
//
// All answers in this backend process share one dispatcher:
//  - FIRST sentences (what a student is actively waiting for) start instantly
//    and are never blocked by anything.
//  - TAIL sentences (generated while the student already listens) are capped
//    at TTS_TAIL_CONCURRENCY in flight, so one student's long answer can
//    never flood the GPU and delay another student's first sound.
// 3: Maya2 batches concurrent requests on the GPU without losing throughput
// (measured on T4: 3 at once = 2.0x real-time combined, same as one alone).
// Parler needed 1 here because it thrashed when overlapped.
const TAIL_CONCURRENCY = parseInt(process.env.TTS_TAIL_CONCURRENCY || "3", 10);
let tailsRunning = 0;
const tailQueue = [];

function runTail(fn) {
  return new Promise((resolve, reject) => {
    const start = () => {
      tailsRunning++;
      fn().then(resolve, reject).finally(() => {
        tailsRunning--;
        const next = tailQueue.shift();
        if (next) next();
      });
    };
    if (tailsRunning < TAIL_CONCURRENCY) start();
    else tailQueue.push(start);
  });
}

// ------------------------------------------------------------- TTS request --

// The container stamps every audio response with X-Model-Version and X-Voice.
// Refuse audio that doesn't match what the cache key claims: caching it would
// serve the wrong voice/model under this key forever.
function checkIdentity(res) {
  const mv = res.headers.get("x-model-version");
  const v = res.headers.get("x-voice");
  if (mv !== MODEL_VERSION || v !== VOICE) {
    const err = new Error(`TTS identity mismatch: got model=${mv} voice=${v}, ` +
                          `expected model=${MODEL_VERSION} voice=${VOICE}`);
    err.fatal = true; // config problem: retrying won't help
    throw err;
  }
}

// POST to the TTS service, retrying once on 429/503/network errors (peak load
// and replica restarts resolve in seconds). Returns the OK response.
async function postTTS(url, body, { retries = 1 } = {}) {
  for (let attempt = 0; ; attempt++) {
    let res = null;
    try {
      res = await fetch(url, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ...body, voice: VOICE }),
      });
    } catch (e) {
      if (attempt >= retries) throw e;
    }
    if (res && res.ok) { checkIdentity(res); return res; }
    const transient = !res || res.status === 429 || res.status === 503;
    if (transient && attempt < retries) {
      await new Promise(r => setTimeout(r, 1500 * (attempt + 1)));
      continue;
    }
    throw new Error(`TTS ${res ? res.status : "network error"} for "${body.text.slice(0, 40)}..."`);
  }
}

async function generateSentence(sentence, language, format, opts = {}) {
  const res = await postTTS(TTS_URL, { text: sentence, language, format }, opts);
  return {
    audio: Buffer.from(await res.arrayBuffer()),
    audioSeconds: parseFloat(res.headers.get("x-audio-seconds") || "0"),
    generationSeconds: parseFloat(res.headers.get("x-generation-seconds") || "0"),
  };
}

// ---------------------------------------------------------------- pipeline --

// Async generator: yields sentences IN ORIGINAL ORDER as their audio becomes
// available. A sentence that fails after retry yields { audio: null } — the
// app shows text for it and the lesson never blocks on audio (spec rule).
//
// Dispatch strategy (priority first sound): the first UNCACHED sentence runs
// ALONE on the GPU so nothing slows it down — it is the only one the student
// is actively waiting for. The remaining misses fire in parallel the moment
// it finishes, generating while the first sentence plays. Cache lookups are
// never gated — hits resolve instantly regardless of position.
async function* synthesizeAnswer(answerText, opts = {}) {
  const { language = "hindi", format = "mp3", cache = defaultCache,
          firstAlone = true, opener = false } = opts;
  const sentences = splitSentences(answerText);
  // opener: true prepends an opener + bridge pair (~3-4s of pre-rendered
  // speech) so the first generated sentence is usually ready when they end;
  // a string prepends that exact line only. Pre-rendered = cache hits =
  // first sound ~instantly while the real first sentence generates behind.
  if (opener) {
    const { pickOpenerPair } = require("./openers");
    if (typeof opener === "string") sentences.unshift(opener);
    else sentences.unshift(...pickOpenerPair(language));
  }

  let releaseRest;
  const gate = firstAlone
    ? new Promise(resolve => { releaseRest = resolve; })
    : Promise.resolve();
  let firstMissTaken = false;

  const jobs = sentences.map((text, index) => (async () => {
    const key = cacheKey(text, language, format);
    const hit = await cache.get(key);
    if (hit) return { index, text, key, audio: hit, cached: true };

    const isFirstMiss = !firstMissTaken && (firstMissTaken = true);
    if (!isFirstMiss) await gate; // wait until the first sound is secured

    // Best-effort in-flight dedup (plan §6): if this exact sentence is already
    // generating in this process, reuse that promise instead of paying twice.
    let flight = inflight.get(key);
    let piggybacked = true;
    if (!flight) {
      piggybacked = false;
      const run = () => generateSentence(text, language, format);
      flight = (isFirstMiss ? run() : runTail(run)); // firsts bypass the tail cap
      inflight.set(key, flight);
      flight.finally(() => inflight.delete(key)).catch(() => {});
    }
    const r = await flight.catch(err => ({ error: err }));
    if (isFirstMiss && releaseRest) releaseRest();
    if (r.error) return { index, text, key, audio: null, cached: false, error: r.error.message };
    if (!piggybacked) cache.set(key, r.audio).catch(() => {}); // write-through, non-blocking
    return { index, text, key, audio: r.audio, cached: false,
             audioSeconds: r.audioSeconds, generationSeconds: r.generationSeconds };
  })());

  try {
    for (const job of jobs) yield await job; // ordered delivery
  } finally {
    if (releaseRest) releaseRest(); // never leave later sentences gated
  }
}

const defaultCache = memoryCache();
const inflight = new Map(); // key -> in-flight generation promise (plan §6)

// ------------------------------------------------- response contract (plan §4) --

// Runs the pipeline to completion and returns the manifest the app consumes.
// opts.urlFor(key, part) issues the CDN/Blob URL for a stored sentence
// (plan §5 — URL issuance belongs to the backend); without it, audio_url is
// null and callers stream part.audio themselves via synthesizeAnswer().
async function synthesizeAnswerManifest(answerText, opts = {}) {
  const requestId = opts.requestId || crypto.randomUUID();
  const sentences = [];
  for await (const part of synthesizeAnswer(answerText, opts)) {
    sentences.push({
      sequence: part.index,
      status: part.audio ? "ready" : "failed",
      audio_url: part.audio && opts.urlFor ? opts.urlFor(part.key, part) : null,
      duration_ms: part.audioSeconds != null
        ? Math.round(part.audioSeconds * 1000)
        : (part.audio ? Math.round(part.audio.length / 8) : null), // 64kbps ≈ 8 B/ms
      cached: !!part.cached,
    });
  }
  return { request_id: requestId, model_version: MODEL_VERSION, sentences };
}

// --------------------------------------------------------------- streaming --
//
// With Maya2 the first audio of a NEW sentence arrives in ~100 ms and
// generation runs ~2x faster than playback, so streaming removes both the
// initial wait and mid-answer gaps without openers.
//
// streamSentence: cache hit -> the whole clip at once. Miss -> MP3 bytes as
// the GPU produces them; the complete clip is written to the cache only if
// the stream finished cleanly (the container aborts the connection on any
// mid-stream failure, so a truncated clip is never cached).
async function* streamSentence(text, opts = {}) {
  const { language = "hindi", cache = defaultCache } = opts;
  const key = cacheKey(text, language, "mp3");
  const hit = await cache.get(key);
  if (hit) { yield hit; return; }

  const res = await postTTS(STREAM_URL, { text, language }, opts);
  const parts = [];
  for await (const chunk of res.body) { // throws if the container aborts
    const b = Buffer.from(chunk);
    parts.push(b);
    yield b;
  }
  const full = Buffer.concat(parts);
  if (full.length) cache.set(key, full).catch(() => {});
}

// streamAnswer: the whole answer as one ordered byte stream. Yields
// { sequence, text, chunk } in sentence order. Every MP3 (cached or live) uses
// identical encoder settings with no ID3/Xing headers, so the chunks can be
// written straight into ONE continuous audio/mpeg HTTP response.
// A sentence that fails yields { sequence, text, error } and the stream moves
// on: the app shows that sentence as text; the lesson never blocks on audio.
// Sentences stream one after another: at 2x real-time, sentence n finishes
// generating while it is still playing, so n+1 is ready in time.
async function* streamAnswer(answerText, opts = {}) {
  const sentences = splitSentences(answerText);
  for (let i = 0; i < sentences.length; i++) {
    try {
      for await (const chunk of streamSentence(sentences[i], opts)) {
        yield { sequence: i, text: sentences[i], chunk };
      }
    } catch (e) {
      if (e.fatal) throw e; // misconfiguration: surface it, don't mask it
      yield { sequence: i, text: sentences[i], error: e.message };
    }
  }
}

module.exports = { synthesizeAnswer, synthesizeAnswerManifest,
                   streamSentence, streamAnswer, splitSentences,
                   cacheKey, normalizeText, blobPath, memoryCache,
                   VOICE, TTS_URL, STREAM_URL, TTS_BASE_URL, MODEL_VERSION };
