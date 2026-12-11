// Upload pre-rendered lab clips to the Blob cache (container tts-audio), straight from
// lab-audio-output/tts/, using the same store, paths and headers as the live backend.
//
//   AZURE_STORAGE_CS="<connection string>" node upload-lab-audio.js [listFile]
//
// listFile: one path per line, tts/<2>/<key>.mp3 (default ../lab-audio-output/upload-list.txt).
// Clips already in Blob are skipped (the live service may have made them first).

"use strict";

const fs = require("fs");
const path = require("path");
const { blobStore } = require("./stores");

const OUT = path.resolve(__dirname, "../lab-audio-output");
const LIST = path.resolve(process.argv[2] || path.join(OUT, "upload-list.txt"));
const CONCURRENCY = 8;

(async () => {
  if (!process.env.AZURE_STORAGE_CS) {
    console.error("Set AZURE_STORAGE_CS to the storage account connection string.");
    process.exit(1);
  }
  const store = blobStore({ connectionString: process.env.AZURE_STORAGE_CS });
  const files = fs.readFileSync(LIST, "utf8").split("\n").map(s => s.trim()).filter(Boolean);
  for (const f of files) {
    if (!/^tts\/[0-9a-f]{2}\/[0-9a-f]{64}\.mp3$/.test(f) || !fs.existsSync(path.join(OUT, f))) {
      console.error(`bad or missing entry: ${f}`);
      process.exit(1);
    }
  }
  let up = 0, skip = 0, fail = 0;
  const queue = [...files];
  await Promise.all(Array.from({ length: CONCURRENCY }, async () => {
    for (let f; (f = queue.shift()); ) {
      const key = path.basename(f, ".mp3");
      try {
        if (await store.get(key)) { skip++; continue; }
        await store.set(key, fs.readFileSync(path.join(OUT, f)));
        up++;
      } catch (e) {
        fail++;
        console.log(`FAIL ${f}: ${e.message}`);
      }
      if ((up + skip + fail) % 100 === 0) console.log(`${up + skip + fail}/${files.length}`);
    }
  }));
  console.log(`Done: ${up} uploaded, ${skip} already in Blob, ${fail} failed (of ${files.length}).`);
  if (fail) process.exitCode = 1;
})();
