// Pre-render batch job (spec/plan): generate fixed content ONCE into the
// cache store so the live path finds it as ordinary cache hits.
//
//   node prerender.js                       # all openers, all languages
//   node prerender.js --file lines.txt --language hindi
//                                           # one sentence per line from a file
//
// Store: Azure Blob when AZURE_STORAGE_CS is set (same keys the live backend
// uses), otherwise a local ./tts-store folder in the Blob layout, which can be
// uploaded to Blob later (azcopy) or re-run against Blob directly.
// Already-stored keys are skipped, so re-runs are incremental and free.

"use strict";

const fs = require("fs");
const { cacheKey, splitSentences, TTS_URL, blobPath, VOICE, MODEL_VERSION } = require("./tts-pipeline");
const { diskStore, blobStore } = require("./stores");
const { OPENERS, BRIDGES } = require("./openers");

const CONCURRENCY = parseInt(process.env.PRERENDER_CONCURRENCY || "2", 10);

function workList() {
  const args = process.argv.slice(2);
  const fileIx = args.indexOf("--file");
  const langIx = args.indexOf("--language");
  if (fileIx !== -1) {
    const language = langIx !== -1 ? args[langIx + 1] : "hindi";
    const lines = fs.readFileSync(args[fileIx + 1], "utf8").split("\n").map(s => s.trim()).filter(Boolean);
    // same splitter as the live pipeline, so keys always match
    return lines.flatMap(line => splitSentences(line).map(text => ({ text, language })));
  }
  return [OPENERS, BRIDGES].flatMap(set =>
    Object.entries(set).flatMap(([language, list]) =>
      list.map(text => ({ text, language }))));
}

async function generate(text, language) {
  // Batch job: 503 = replica cold-starting, 429 = busy — wait and retry
  // (up to ~5 min) instead of failing the item.
  for (let attempt = 0; ; attempt++) {
    const res = await fetch(TTS_URL, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text, language, voice: VOICE }),
    }).catch(() => null);
    if (res && res.ok) {
      const mv = res.headers.get("x-model-version"), v = res.headers.get("x-voice");
      if (mv !== MODEL_VERSION || v !== VOICE) {
        throw new Error(`identity mismatch: service gave model=${mv} voice=${v}, ` +
                        `cache keys expect model=${MODEL_VERSION} voice=${VOICE}`);
      }
      return {
        buf: Buffer.from(await res.arrayBuffer()),
        gen: parseFloat(res.headers.get("x-generation-seconds") || "0"),
        audio: parseFloat(res.headers.get("x-audio-seconds") || "0"),
      };
    }
    const status = res ? res.status : "network";
    if ((status === 503 || status === 429 || status === "network") && attempt < 20) {
      if (attempt === 0) console.log(`  wait   ${language.padEnd(7)} "${text}"  (HTTP ${status}, retrying...)`);
      await new Promise(r => setTimeout(r, 15000));
      continue;
    }
    throw new Error(`HTTP ${status}`);
  }
}

(async () => {
  const store = process.env.AZURE_STORAGE_CS
    ? blobStore({ connectionString: process.env.AZURE_STORAGE_CS })
    : diskStore(__dirname + "/tts-store");
  console.log(`Store: ${process.env.AZURE_STORAGE_CS ? "Azure Blob" : "local ./tts-store"}   TTS: ${TTS_URL}\n`);

  const items = workList();
  let done = 0, skipped = 0, failed = 0, genSum = 0, audioSum = 0;

  const queue = [...items];
  await Promise.all(Array.from({ length: CONCURRENCY }, async () => {
    for (;;) {
      const item = queue.shift();
      if (!item) return;
      const key = cacheKey(item.text, item.language);
      if (await store.get(key)) {
        skipped++;
        console.log(`  skip   ${item.language.padEnd(7)} "${item.text}"`);
        continue;
      }
      try {
        const r = await generate(item.text, item.language);
        await store.set(key, r.buf);
        done++; genSum += r.gen; audioSum += r.audio;
        console.log(`  stored ${item.language.padEnd(7)} "${item.text}"  (${r.audio.toFixed(1)}s audio, ${r.gen.toFixed(1)}s gen) -> ${blobPath(key)}`);
      } catch (e) {
        failed++;
        console.log(`  FAIL   ${item.language.padEnd(7)} "${item.text}"  ${e.message}`);
      }
    }
  }));

  console.log(`\nDone: ${done} generated (${audioSum.toFixed(1)}s audio, ${genSum.toFixed(1)}s GPU), ${skipped} already stored, ${failed} failed.`);
  if (failed) process.exitCode = 1;
})();
