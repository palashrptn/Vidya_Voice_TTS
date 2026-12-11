#!/usr/bin/env python3
"""Pre-record lab experiment narration with Maya2 (voice Charvi) on this Mac's GPU.

Output (ready for a manual upload to Azure Blob, same paths):
    <out>/labs/<experiment_id>/<language>/<step>.mp3
    <out>/labs/manifest.json            one entry per file: text, duration, voice, model, blob path

Examples:
    .venv/bin/python generate_lab_audio.py --input lessons.csv --estimate     # count + time estimate only
    .venv/bin/python generate_lab_audio.py --input lessons.csv                # generate (resumable)
    .venv/bin/python generate_lab_audio.py --input lessons.csv --only phy-01-magnets --languages hindi

Lab sentences for the live app's cache (backend/lab's_voice/sentences-to-record.csv):
    .venv/bin/python generate_lab_audio.py --input "../../backend/lab's_voice/sentences-to-record.csv" --lab maths
    -> <out>/tts/<2>/<key>.mp3 (the Blob layout of container tts-audio) + <out>/tts-manifest.json

Input: CSV or JSON, see README.md and lessons.sample.csv.
  CSV long : experiment_id, step, language, text
  CSV wide : experiment_id, step, hindi, marathi, english
  JSON     : [{"experiment_id": "...", "steps": [{"step": "01-intro", "hindi": "...", "english": "..."}]}]

Resumable: a file is skipped when it exists and its text is unchanged (manifest
text_sha1). Edited lines are re-recorded. Ctrl+C is safe; re-run to continue.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_OUT = HERE.parents[1] / "lab-audio-output"
LANG_NAMES = {"hindi": "hindi", "hi": "hindi", "marathi": "marathi", "mr": "marathi",
              "english": "english", "en": "english"}
MODEL_VERSION = "maya2-native-1.0"
MP3_BITRATE = "64k"            # same encoding as the Azure service (clips concatenate cleanly)
MAC_RTF = 0.40                 # measured on the M1 Pro, batch 8: 1 s of audio per 2.5 s of compute


# ------------------------------------------------------------------ input
def slug(s, what):
    s0 = str(s).strip()
    s = re.sub(r"[^a-z0-9_-]+", "-", s0.lower()).strip("-")
    if not s:
        raise ValueError(f"empty {what}: {s0!r}")
    return s


def step_name(s):
    s = str(s).strip()
    return f"{int(s):02d}" if s.isdigit() else slug(s, "step")


def read_lines(path):
    """-> list of dict(experiment_id, step, language, text)."""
    p = Path(path)
    rows = []
    if p.suffix.lower() == ".json":
        data = json.loads(p.read_text(encoding="utf-8"))
        for exp in data:
            for st in exp["steps"]:
                texts = st.get("text") if isinstance(st.get("text"), dict) else st
                for k, v in texts.items():
                    if k.lower() in LANG_NAMES and v and str(v).strip():
                        rows.append({"experiment_id": exp["experiment_id"], "step": st["step"],
                                     "language": k, "text": v})
    else:
        with open(p, newline="", encoding="utf-8-sig") as f:
            rd = csv.DictReader(f)
            cols = [c.strip().lower() for c in rd.fieldnames or []]
            for raw in rd:
                r = {k.strip().lower(): (v or "") for k, v in raw.items() if k}
                if "text" in cols:
                    if r.get("text", "").strip():
                        rows.append(r)
                else:
                    for c in cols:
                        if c in LANG_NAMES and r.get(c, "").strip():
                            rows.append({"experiment_id": r["experiment_id"], "step": r["step"],
                                         "language": c, "text": r[c]})
    out, seen = [], {}
    for i, r in enumerate(rows, 1):
        lang = LANG_NAMES.get(str(r["language"]).strip().lower())
        if not lang:
            raise ValueError(f"row {i}: unknown language {r['language']!r} (use hindi / marathi / english)")
        e, s = slug(r["experiment_id"], "experiment_id"), step_name(r["step"])
        text = " ".join(str(r["text"]).split())
        rel = f"labs/{e}/{lang}/{s}.mp3"
        if rel in seen:
            raise ValueError(f"duplicate line {rel} (rows {seen[rel]} and {i})")
        seen[rel] = i
        out.append({"experiment_id": e, "step": s, "language": lang, "text": text, "path": rel,
                    "text_sha1": hashlib.sha1(f"{lang}|{text}".encode()).hexdigest()})
    return out


def is_sentence_csv(path):
    """True for backend/lab's_voice/sentences-to-record.csv (columns file, lab, language, text)."""
    if Path(path).suffix.lower() != ".csv":
        return False
    with open(path, newline="", encoding="utf-8-sig") as f:
        head = next(csv.reader(f), [])
    return "file" in [c.strip().lower() for c in head]


def read_sentences(path, voice, labs=None):
    """sentences-to-record.csv -> one line per sentence, saved at its backend cache path
    tts/<2>/<sha256(text|voice|language|model|mp3)>.mp3, so the live app finds it as a cache hit.
    The key is recomputed from the text and must equal the file name (else the clip would never be used)."""
    out = []
    with open(path, newline="", encoding="utf-8-sig") as f:
        for i, r in enumerate(csv.DictReader(f), 2):
            r = {k.strip().lower(): (v or "") for k, v in r.items() if k}
            if labs and r["lab"].strip().lower() not in labs:
                continue
            lang = LANG_NAMES.get(r["language"].strip().lower())
            if not lang:
                raise ValueError(f"row {i}: unknown language {r['language']!r}")
            text = " ".join(r["text"].split())           # = backend normalizeText
            rel = r["file"].strip()
            key = hashlib.sha256(f"{text}|{voice}|{lang}|{MODEL_VERSION}|mp3".encode()).hexdigest()
            if rel != f"tts/{key[:2]}/{key}.mp3":
                raise ValueError(f"row {i}: {rel} is not the cache key of its text for voice {voice}, "
                                 f"model {MODEL_VERSION} (re-run tools/lab-lines, or check --voice)")
            out.append({"experiment_id": r["lab"].strip().lower(), "step": key[:12], "language": lang,
                        "text": text, "path": rel,
                        "text_sha1": hashlib.sha1(f"{lang}|{text}".encode()).hexdigest()})
    return out


# ------------------------------------------------------------------ output
def to_mp3(wav, dest):
    tmp = dest.with_suffix(".tmp.mp3")
    dest.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
           "-f", "f32le", "-ar", "24000", "-ac", "1", "-i", "-",
           "-codec:a", "libmp3lame", "-b:a", MP3_BITRATE, "-ac", "1",
           "-id3v2_version", "0", "-write_xing", "0", "-f", "mp3", str(tmp)]
    # ffmpeg can be killed when the Mac sleeps mid-clip (seen: SIGTRAP): retry rather than lose the run
    for attempt in range(5):
        try:
            subprocess.run(cmd, input=wav.astype("float32").tobytes(), check=True)
            break
        except subprocess.CalledProcessError:
            if attempt == 4:
                raise
            time.sleep(10 * (attempt + 1))
    os.replace(tmp, dest)


def load_manifest(path):
    if path.exists():
        return {e["path"]: e for e in json.loads(path.read_text(encoding="utf-8"))["files"]}
    return {}


def save_manifest(path, entries, voice):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    files = sorted(entries.values(), key=lambda e: e["path"])
    tmp.write_text(json.dumps({"voice": voice, "model_version": MODEL_VERSION, "format": "mp3",
                               "bitrate": MP3_BITRATE, "sample_rate": 24000,
                               "updated": dt.datetime.now().isoformat(timespec="seconds"),
                               "count": len(files), "files": files}, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    os.replace(tmp, path)


RESTART_CODE = 75          # worker exit code: "over the memory cap, restart me"
WORKER_ENV = "LAB_AUDIO_WORKER"


def footprint_gb():
    """This process's memory as Activity Monitor's Memory column shows it (macOS phys_footprint)."""
    import ctypes
    class RU(ctypes.Structure):   # rusage_info_v2, up to ri_phys_footprint
        _fields_ = [("uuid", ctypes.c_uint8 * 16)] + [(n, ctypes.c_uint64) for n in (
            "user", "system", "pkg_idle_wkups", "interrupt_wkups", "pageins", "wired_size",
            "resident_size", "phys_footprint", "start", "exit", "child_user", "child_system",
            "child_pkg_idle_wkups", "child_interrupt_wkups", "child_pageins", "child_elapsed",
            "diskio_read", "diskio_written")]
    ru = RU()
    if ctypes.CDLL("/usr/lib/libSystem.B.dylib").proc_pid_rusage(os.getpid(), 2, ctypes.byref(ru)) != 0:
        return 0.0
    return ru.phys_footprint / 2**30


def supervise():
    """Run the real work in a child process; when the child goes over --max-gb it saves,
    exits with RESTART_CODE and is started again (resumes from the manifest, ~30 s model load)."""
    env = dict(os.environ, **{WORKER_ENV: "1"})
    restarts = 0
    while True:
        p = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), *sys.argv[1:]], env=env)
        try:
            rc = p.wait()
        except KeyboardInterrupt:
            rc = p.wait()          # the child got Ctrl+C too and saves its state
            return rc
        if rc != RESTART_CODE:
            if restarts:
                print(f"(worker restarted {restarts}x to stay under the memory cap)")
            return rc
        restarts += 1
        print(f"\n--- memory cap reached: restarting the worker (restart {restarts}) ---\n", flush=True)


def hms(s):
    s = int(s)
    return f"{s // 3600}h {s % 3600 // 60:02d}m" if s >= 3600 else f"{s // 60}m {s % 60:02d}s"


# ------------------------------------------------------------------ main
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--input", required=True, help="lessons CSV or JSON")
    ap.add_argument("--out", default=str(DEFAULT_OUT), help=f"output folder (default {DEFAULT_OUT})")
    ap.add_argument("--voice", default="Charvi")
    ap.add_argument("--languages", help="comma list, e.g. hindi,marathi")
    ap.add_argument("--only", help="comma list of experiment ids")
    ap.add_argument("--lab", help="sentence CSV only: comma list of labs, e.g. maths")
    ap.add_argument("--batch", type=int, default=8, help="lines decoded together (8 is fastest on M1 Pro)")
    ap.add_argument("--force", action="store_true", help="re-record even unchanged lines")
    ap.add_argument("--estimate", action="store_true", help="only count lines and estimate the time")
    ap.add_argument("--max-gb", type=float, default=12.0,
                    help="memory cap (Activity Monitor's Memory column); over it the worker saves and "
                         "restarts itself. 0 = no cap. Default 12")
    a = ap.parse_args()
    if a.max_gb and not a.estimate and os.environ.get(WORKER_ENV) != "1":
        sys.exit(supervise())

    sentence_mode = is_sentence_csv(a.input)
    if sentence_mode:
        labs = {x.strip().lower() for x in a.lab.split(",")} if a.lab else None
        lines = read_sentences(a.input, a.voice, labs)
    else:
        lines = read_lines(a.input)
    if a.languages:
        keep = {LANG_NAMES[x.strip().lower()] for x in a.languages.split(",")}
        lines = [l for l in lines if l["language"] in keep]
    if a.only:
        keep = {slug(x, "experiment_id") for x in a.only.split(",")}
        lines = [l for l in lines if l["experiment_id"] in keep]

    out = Path(a.out)
    man_path = out / ("tts-manifest.json" if sentence_mode else "labs/manifest.json")
    manifest = load_manifest(man_path)
    todo = [l for l in lines if a.force or not (out / l["path"]).exists()
            or manifest.get(l["path"], {}).get("text_sha1") != l["text_sha1"]
            or manifest.get(l["path"], {}).get("voice") != a.voice]

    n_exp = len({l["experiment_id"] for l in lines})
    by_lang = {}
    for l in lines:
        by_lang[l["language"]] = by_lang.get(l["language"], 0) + 1
    print(f"Input: {len(lines)} lines, {n_exp} experiments  {by_lang}")
    print(f"To record: {len(todo)}  (already done and unchanged: {len(lines) - len(todo)})")
    if not todo:
        print(f"Nothing to do. Files in {out}")
        return

    from maya_mac import MacMaya                      # loads torch only when needed
    if a.estimate:
        # duration prior only (no model weights needed beyond the tokenizer-free prior)
        import s2_serve_controls as S
        from maya_mac import MAYA_SRC, LANGS, CHUNK_S, FRAME, SR
        prior = S.load_prior(str(MAYA_SRC / "configs/text_frames_prior.json"))
        audio = 0.0
        for l in todo:
            lang = LANGS[l["language"]]
            for p in S.split_text(l["text"], lang, prior, CHUNK_S):
                audio += S.expected_frames(prior, lang, len(p))[0] * FRAME / SR
        print(f"Estimated audio: {hms(audio)}  (~{audio / 60:.0f} min)")
        print(f"Estimated time on this Mac: ~{hms(audio / MAC_RTF)} "
              f"(+ ~1 min model load). Disk: ~{audio * 8 / 1024:.0f} MB of MP3.")
        return

    print(f"Loading Maya2 ({a.voice}) on the Mac GPU ...", flush=True)
    m = MacMaya(voice=a.voice)
    todo.sort(key=lambda l: (l["language"], len(l["text"])))  # similar lengths decode together
    by_path = {l["path"]: l for l in todo}
    exp_audio = sum(m.expected_audio_s(l["text"], l["language"]) for l in todo)
    t0, done_audio, n = time.time(), 0.0, 0
    print(f"Recording {len(todo)} lines (~{hms(exp_audio)} of audio, "
          f"estimated {hms(exp_audio / MAC_RTF)}). Ctrl+C is safe; re-run to resume.\n", flush=True)
    try:
        for key, wav, info in m.synth_many(((l["path"], l["text"], l["language"]) for l in todo), batch=a.batch):
            l = by_path[key]
            to_mp3(wav, out / key)
            manifest[key] = {k: l[k] for k in ("path", "experiment_id", "step", "language", "text", "text_sha1")} | {
                "duration_s": info["audio_s"], "voice": a.voice, "model_version": MODEL_VERSION,
                "stops": info["stops"], "created": dt.datetime.now().isoformat(timespec="seconds")}
            save_manifest(man_path, manifest, a.voice)
            n += 1
            done_audio += info["audio_s"]
            el = time.time() - t0
            rate = done_audio / el if el else MAC_RTF
            left = max(0.0, exp_audio - done_audio) / max(rate, 1e-6)
            warn = "  <-- check: hit the length cap" if "cap" in info["stops"] else ""
            gb = footprint_gb()
            print(f"[{n}/{len(todo)}] {key}  {info['audio_s']:.1f}s audio | "
                  f"speed {rate:.2f}x | left ~{hms(left)} | mem {gb:.1f} GB{warn}", flush=True)
            # n >= 5: never restart-loop when the cap is set below what the model needs to load
            if a.max_gb and os.environ.get(WORKER_ENV) == "1" and gb > a.max_gb and n >= 5:
                print(f"Memory {gb:.1f} GB > cap {a.max_gb:g} GB: {n} files saved, restarting.", flush=True)
                sys.exit(RESTART_CODE)
    except KeyboardInterrupt:
        print(f"\nStopped. {n} files saved; re-run the same command to continue.")
        return
    el = time.time() - t0
    print(f"\nDone: {n} files, {hms(done_audio)} of audio in {hms(el)} "
          f"(speed {done_audio / el:.2f}x). Output: {out}")


if __name__ == "__main__":
    main()
