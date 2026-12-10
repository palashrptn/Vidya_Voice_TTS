// Cache/storage adapters for the TTS pipeline.
// Every store implements: get(key) -> Buffer|null, set(key, Buffer) -> Promise.
//
// Production wiring: layered(redisStore(...), blobStore(...)) — Redis answers
// hot lookups in ~5-20 ms, Blob is the permanent layer; a Redis miss that hits
// Blob is backfilled into Redis.
//
// Dependencies (only loaded when the store is used):
//   npm install ioredis @azure/storage-blob

"use strict";

const { blobPath } = require("./tts-pipeline");

// Layer stores fastest-first. get() returns the first hit and backfills the
// faster layers; set() writes through to every layer. A failing layer is
// skipped (logged), never fatal: audio still plays, it just isn't cached there.
function layered(...stores) {
  return {
    async get(key) {
      for (let i = 0; i < stores.length; i++) {
        const v = await stores[i].get(key).catch(e => { warn("get", e); return null; });
        if (v) {
          for (let j = 0; j < i; j++) stores[j].set(key, v).catch(e => warn("backfill", e));
          return v;
        }
      }
      return null;
    },
    async set(key, buf) {
      const results = await Promise.allSettled(stores.map(s => s.set(key, buf)));
      results.filter(r => r.status === "rejected").forEach(r => warn("set", r.reason));
    },
  };
}

function warn(op, e) {
  console.warn(`[tts-cache] ${op} failed: ${e && e.message ? e.message : e}`);
}

// Local disk — same layout as Blob (tts/{first2}/{hash}.mp3). For local
// testing and as the staging output of prerender.js before Blob exists.
function diskStore(rootDir) {
  const fs = require("fs/promises");
  const path = require("path");
  return {
    async get(key) {
      try { return await fs.readFile(path.join(rootDir, blobPath(key))); }
      catch { return null; }
    },
    async set(key, buf) {
      const p = path.join(rootDir, blobPath(key));
      await fs.mkdir(path.dirname(p), { recursive: true });
      await fs.writeFile(p, buf);
    },
  };
}

// Azure Blob Storage — the permanent cache. No TTL: storage is cheap,
// regeneration is not. Path convention: tts/{first2 of hash}/{hash}.mp3.
// The container is created (private) on first use if it doesn't exist.
function blobStore({ connectionString, containerName = "tts-audio" }) {
  const { BlobServiceClient } = require("@azure/storage-blob");
  const container = BlobServiceClient
    .fromConnectionString(connectionString)
    .getContainerClient(containerName);
  let ready = null;
  const ensure = () => (ready ??= container.createIfNotExists().catch(e => { ready = null; throw e; }));
  return {
    async get(key) {
      await ensure();
      try {
        return await container.getBlockBlobClient(blobPath(key)).downloadToBuffer();
      } catch (e) {
        if (e.statusCode === 404) return null;
        throw e;
      }
    },
    async set(key, buf) {
      await ensure();
      await container.getBlockBlobClient(blobPath(key)).uploadData(buf, {
        blobHTTPHeaders: { blobContentType: "audio/mpeg",
                           blobCacheControl: "public, max-age=31536000, immutable" },
      });
    },
  };
}

// Redis — the hot layer. Configure the server with maxmemory-policy
// allkeys-lru so popular clips stay and cold ones are evicted; ttlSeconds is a
// safety net. Azure Cache for Redis URL form: rediss://:<key>@<name>.redis.cache.windows.net:6380
function redisStore({ url, ttlSeconds = 30 * 24 * 3600, prefix = "tts:" }) {
  const Redis = require("ioredis");
  // Commands may wait for the (re)connection, but never longer than
  // commandTimeout: a Redis outage costs a request at most 500 ms, then the
  // layered cache falls through to Blob / the TTS service.
  const client = new Redis(url, { maxRetriesPerRequest: 1, commandTimeout: 500 });
  client.on("error", e => warn("redis", e)); // don't crash the backend on Redis outages
  return {
    async get(key) {
      return (await client.getBuffer(prefix + key)) || null;
    },
    async set(key, buf) {
      await client.set(prefix + key, buf, "EX", ttlSeconds);
    },
    client, // exposed for rate-limit counters / health checks
  };
}

module.exports = { layered, diskStore, blobStore, redisStore };
