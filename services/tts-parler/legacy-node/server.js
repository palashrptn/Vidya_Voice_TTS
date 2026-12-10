// Vidya TTS microservice — Node/Express front, Python inference worker.
// POST /api/tts {text, language, format?, voice_description?} -> MP3 (default) or WAV
// GET  /healthz -> {status, device}   (503 until the model is loaded + warmed up)

"use strict";

const express = require("express");
const { spawn } = require("child_process");
const { randomUUID } = require("crypto");
const readline = require("readline");
const fs = require("fs/promises");
const path = require("path");

const PORT = parseInt(process.env.PORT || "8000", 10);
const MAX_CHARS = parseInt(process.env.MAX_CHARS || "800", 10);
const MP3_BITRATE = process.env.MP3_BITRATE || "64k";
const PYTHON_BIN = process.env.PYTHON_BIN || "python3";

// Vidya's voice — Sunita across all languages. Frozen: this string is part of
// every cache key downstream.
const SUNITA =
  "Sunita, a young Indian woman, speaks in a bright, warm and cheerful " +
  "voice with a slightly high pitch, like an enthusiastic young teacher " +
  "talking to children. She speaks slightly fast, clearly and expressively, " +
  "with very clear audio and no background noise.";

const VOICES = {
  hindi: process.env.VOICE_HINDI || SUNITA,
  marathi: process.env.VOICE_MARATHI || SUNITA,
  english: process.env.VOICE_ENGLISH || SUNITA,
};

// ---------------------------------------------------------------- worker ----

const state = { ready: false, device: null };
const pending = new Map(); // id -> {resolve, reject}

const worker = spawn(PYTHON_BIN, [path.join(__dirname, "tts_worker.py")], {
  stdio: ["pipe", "pipe", "inherit"], // worker logs flow to our stderr
});

worker.on("exit", (code, signal) => {
  console.error(`tts_worker exited (code=${code} signal=${signal}); shutting down`);
  for (const { reject } of pending.values()) reject(new Error("worker exited"));
  process.exit(1); // let the orchestrator restart the whole container
});

readline.createInterface({ input: worker.stdout }).on("line", (line) => {
  let msg;
  try {
    msg = JSON.parse(line);
  } catch {
    console.error("unparseable worker line:", line.slice(0, 200));
    return;
  }
  if (msg.event === "ready") {
    state.ready = true;
    state.device = msg.device;
    console.log(`worker ready on ${msg.device}`);
    return;
  }
  const p = pending.get(msg.id);
  if (!p) return;
  pending.delete(msg.id);
  if (msg.error) p.reject(new Error(msg.error));
  else p.resolve(msg);
});

function generate(text, voice) {
  return new Promise((resolve, reject) => {
    const id = randomUUID();
    pending.set(id, { resolve, reject });
    worker.stdin.write(JSON.stringify({ id, text, voice }) + "\n");
  });
}

// ---------------------------------------------------------------- ffmpeg ----

function wavToMp3(wavPath) {
  return new Promise((resolve, reject) => {
    const ff = spawn("ffmpeg", [
      "-loglevel", "error",
      "-i", wavPath,
      "-codec:a", "libmp3lame", "-b:a", MP3_BITRATE, "-ac", "1",
      "-f", "mp3", "pipe:1",
    ]);
    const out = [];
    const err = [];
    ff.stdout.on("data", (d) => out.push(d));
    ff.stderr.on("data", (d) => err.push(d));
    ff.on("error", reject);
    ff.on("close", (code) => {
      if (code !== 0) {
        reject(new Error(`ffmpeg failed: ${Buffer.concat(err).toString().slice(0, 300)}`));
      } else {
        resolve(Buffer.concat(out));
      }
    });
  });
}

// ------------------------------------------------------------------- app ----

const app = express();
app.use(express.json({ limit: "64kb" }));

app.get("/healthz", (req, res) => {
  if (!state.ready) return res.status(503).json({ status: "loading", device: null });
  res.json({ status: "ok", device: state.device });
});

app.post("/api/tts", async (req, res) => {
  const body = req.body || {};
  const text = typeof body.text === "string" ? body.text.trim() : "";
  if (!text) return res.status(400).json({ error: "text is required" });
  if (text.length > MAX_CHARS) {
    return res.status(413).json({ error: `text too long (max ${MAX_CHARS} chars)` });
  }
  const language = String(body.language || "hindi").toLowerCase();
  const voice = body.voice_description || VOICES[language];
  if (!voice) return res.status(400).json({ error: `unknown language '${language}'` });
  const format = String(body.format || "mp3").toLowerCase();
  if (format !== "mp3" && format !== "wav") {
    return res.status(400).json({ error: "format must be mp3 or wav" });
  }
  if (!state.ready) return res.status(503).json({ error: "model still loading" });

  let wavPath;
  try {
    const r = await generate(text, voice);
    wavPath = r.path;
    let bodyBytes, mime;
    if (format === "mp3") {
      bodyBytes = await wavToMp3(wavPath);
      mime = "audio/mpeg";
    } else {
      bodyBytes = await fs.readFile(wavPath);
      mime = "audio/wav";
    }
    console.log(
      `Generated ${r.audio_seconds}s audio in ${r.generation_seconds}s ` +
      `(${text.length} chars, ${language}, ${format}, ${bodyBytes.length} bytes)`
    );
    res.set({
      "Content-Type": mime,
      "Cache-Control": "public, max-age=86400",
      "X-Audio-Seconds": String(r.audio_seconds),
      "X-Generation-Seconds": String(r.generation_seconds),
    });
    res.send(bodyBytes);
  } catch (e) {
    console.error("tts failed:", e.message);
    res.status(500).json({ error: "generation failed" });
  } finally {
    if (wavPath) fs.unlink(wavPath).catch(() => {});
  }
});

app.listen(PORT, "0.0.0.0", () => {
  console.log(`Vidya TTS listening on :${PORT} (model loading in background)`);
});
