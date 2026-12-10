// Integration tests for the cache adapters against REAL Redis + Blob.
// Local:  docker run -d -p 6379:6379 redis:7-alpine
//         docker run -d -p 10000:10000 mcr.microsoft.com/azure-storage/azurite azurite-blob --blobHost 0.0.0.0
//         node test-stores.js
// Azure:  REDIS_URL=rediss://... AZURE_STORAGE_CS="..." node test-stores.js
// LIVE=1 also streams one real answer through the TTS service with the
// layered cache (uses a few seconds of GPU).

"use strict";

const { layered, redisStore, blobStore } = require("./stores");
const p = require("./tts-pipeline");

const REDIS_URL = process.env.REDIS_URL || "redis://127.0.0.1:6379";
const AZURE_STORAGE_CS = process.env.AZURE_STORAGE_CS ||
  // Azurite's public, documented development-account key (not a secret)
  "DefaultEndpointsProtocol=http;AccountName=devstoreaccount1;" +
  "AccountKey=Eby8vdM02xNOcqFlqUwJPLlmEtlCDXJ1OUzFT50uSRZ6IFsuFq2UVErCz4I6tq/K1SZFPTOtr/KBHBeksoGMGw==;" +
  "BlobEndpoint=http://127.0.0.1:10000/devstoreaccount1;";
const CONTAINER = process.env.TTS_BLOB_CONTAINER || "tts-audio-test";

let pass = 0, fail = 0;
const t = (name, cond, extra = "") => {
  console.log(`${cond ? "PASS" : "FAIL"}  ${name}${extra ? "  " + extra : ""}`);
  cond ? pass++ : fail++;
};
const same = (a, b) => !!a && !!b && Buffer.compare(a, b) === 0;

(async () => {
  const redis = redisStore({ url: REDIS_URL, prefix: "tts-test:" });
  const blob = blobStore({ connectionString: AZURE_STORAGE_CS, containerName: CONTAINER });
  const cache = layered(redis, blob);
  const audio = Buffer.from([0xff, 0xf3, 0x44, 0xc4, ...Array(400).fill(7)]); // binary, incl. 0xff bytes
  const key = p.cacheKey(`store test ${Date.now()}`, "hindi");

  t("redis: miss returns null", (await redis.get(key)) === null);
  await redis.set(key, audio);
  t("redis: binary round-trip exact", same(await redis.get(key), audio));
  t("redis: TTL set", (await redis.client.ttl("tts-test:" + key)) > 0);

  t("blob: miss returns null (container auto-created)", (await blob.get(key)) === null);
  await blob.set(key, audio);
  t("blob: binary round-trip exact", same(await blob.get(key), audio));

  const key2 = p.cacheKey(`layered ${Date.now()}`, "hindi");
  await cache.set(key2, audio);
  t("layered: write-through reaches Redis", same(await redis.get(key2), audio));
  t("layered: write-through reaches Blob", same(await blob.get(key2), audio));

  const key3 = p.cacheKey(`backfill ${Date.now()}`, "hindi");
  await blob.set(key3, audio); // only in Blob (e.g. pre-rendered content)
  t("layered: Blob hit is served", same(await cache.get(key3), audio));
  await new Promise(r => setTimeout(r, 100));
  t("layered: Blob hit backfilled into Redis", same(await redis.get(key3), audio));

  // Redis outage must not break audio delivery
  const deadRedis = redisStore({ url: "redis://127.0.0.1:6390", prefix: "x:" });
  const degraded = layered(deadRedis, blob);
  t("Redis down: still served from Blob", same(await degraded.get(key3), audio));
  let threw = false;
  try { await degraded.set(p.cacheKey(`deg ${Date.now()}`, "hindi"), audio); } catch { threw = true; }
  t("Redis down: write doesn't throw", !threw);
  deadRedis.client.disconnect();

  if (process.env.LIVE === "1") {
    console.log(`\nLIVE: streaming via ${p.TTS_BASE_URL} with Redis+Blob cache`);
    const answer = `Today we learn about magnets. A magnet pulls iron toward it. Test ${Date.now() % 1000}.`;
    for (const run of ["live", "cached"]) {
      const t0 = Date.now(); let first = null; const bufs = []; let errs = 0;
      for await (const x of p.streamAnswer(answer, { language: "english", cache })) {
        if (x.error) { errs++; console.log("   ", x.error); continue; }
        if (first === null) first = Date.now() - t0;
        bufs.push(x.chunk);
      }
      await new Promise(r => setTimeout(r, 300));
      console.log(`  ${run}: first audio ${first} ms, ${Buffer.concat(bufs).length} bytes, errors ${errs}`);
      if (run === "cached") t("LIVE: second play served from cache in < 200 ms", first !== null && first < 200, `${first} ms`);
      else t("LIVE: streamed with no errors", errs === 0 && first !== null);
    }
    const s = p.splitSentences(answer);
    const inRedis = await Promise.all(s.map(x => redis.get(p.cacheKey(x, "english"))));
    const inBlob = await Promise.all(s.map(x => blob.get(p.cacheKey(x, "english"))));
    t("LIVE: every sentence written to Redis", inRedis.every(Boolean));
    t("LIVE: every sentence written to Blob", inBlob.every(Boolean));
  }

  redis.client.disconnect();
  console.log(`\n=== ${pass} passed, ${fail} failed`);
  process.exit(fail ? 1 : 0);
})().catch(e => { console.error("FATAL", e); process.exit(1); });
