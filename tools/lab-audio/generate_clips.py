#!/usr/bin/env python3
"""Record the lab sentences listed in backend/lab's_voice/lines.json with Maya2 (Charvi) on this Mac,
under the EXACT names the VidyaNX backend looks up in Blob:

    <out>/tts/<first 2 of hash>/<hash>.mp3      hash = sha256(sentence|Charvi|language|maya2-native-1.0|mp3)
    <out>/manifest.json                         hash -> text, language, lab, where it is used, duration

lines.json comes from tools/lab-lines (extract.ts + select.mjs), which computes the sentences and
hashes with the app's own text functions. Upload <out>/tts to the Blob container as-is; the app then
plays these clips from cache with no code change.

    .venv/bin/python generate_clips.py --lab chemistry --estimate
    caffeinate -i .venv/bin/python generate_clips.py --lab chemistry

Resumable: clips already on disk are skipped. Ctrl+C is safe.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import time
from pathlib import Path

from generate_lab_audio import to_mp3, hms, MAC_RTF

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_LINES = ROOT / "backend" / "lab's_voice" / "lines.json"
DEFAULT_OUT = ROOT / "backend" / "lab's_voice"
VOICE, MODEL = "Charvi", "maya2-native-1.0"
TTS_LANG = {"en": "english", "hi": "hindi", "mr": "marathi"}


def key_of(text, lang):
    """Same as backend tts-pipeline cacheKey (normalizeText = trim + collapse spaces)."""
    norm = " ".join(text.split())
    return hashlib.sha256(f"{norm}|{VOICE}|{TTS_LANG[lang]}|{MODEL}|mp3".encode()).hexdigest()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--lines", default=str(DEFAULT_LINES))
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    ap.add_argument("--lab", help="comma list: chemistry,physics,maths,biology (default: all in lines.json)")
    ap.add_argument("--limit", type=int, help="record at most N clips (testing)")
    ap.add_argument("--batch", type=int, default=8)
    ap.add_argument("--estimate", action="store_true")
    a = ap.parse_args()

    rows = json.loads(Path(a.lines).read_text(encoding="utf-8"))
    labs = {x.strip() for x in a.lab.split(",")} if a.lab else None
    clips = {}
    for r in rows:
        if labs and r["lab"] not in labs:
            continue
        for s in r["sentences"]:
            k = s["key"]
            if k != key_of(s["text"], r["lang"]):
                raise SystemExit(f"hash mismatch for {s['text']!r}: lines.json and this script disagree")
            c = clips.setdefault(k, {"key": k, "text": s["text"], "lang": r["lang"], "lab": r["lab"], "used_in": []})
            c["used_in"].append(f"{r['lab']}/{r['experiment']}/{r['step']}")

    out = Path(a.out)
    path_of = lambda k: out / "tts" / k[:2] / f"{k}.mp3"
    todo = [c for c in clips.values() if not path_of(c["key"]).exists()]
    if a.limit:
        todo = todo[: a.limit]
    print(f"Clips: {len(clips)} total, {len(clips) - len(todo) if not a.limit else len(clips) - len([c for c in clips.values() if not path_of(c['key']).exists()])} done, {len(todo)} to record")
    from maya_mac import MacMaya
    if a.estimate:
        import s2_serve_controls as S
        from maya_mac import MAYA_SRC, FRAME, SR
        prior = S.load_prior(str(MAYA_SRC / "configs/text_frames_prior.json"))
        audio = sum(S.expected_frames(prior, c["lang"], len(c["text"]))[0] for c in todo) * FRAME / SR
        print(f"Estimated audio {hms(audio)}, time on this Mac ~{hms(audio / MAC_RTF)}")
        return

    if not todo and a.estimate:
        return
    man_path = out / "manifest.json"
    manifest = json.loads(man_path.read_text(encoding="utf-8")) if man_path.exists() else {"clips": {}}
    # clips on disk but missing from the manifest (a run killed between manifest saves): add them back
    import subprocess
    missing = [c for c in clips.values() if path_of(c["key"]).exists() and c["key"] not in manifest["clips"]]
    for c in missing:
        k = c["key"]
        dur = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                              str(path_of(k))], capture_output=True, text=True).stdout.strip()
        manifest["clips"][k] = {"file": f"tts/{k[:2]}/{k}.mp3", "text": c["text"], "language": TTS_LANG[c["lang"]],
                                "lab": c["lab"], "used_in": c["used_in"], "duration_s": round(float(dur or 0), 2),
                                "stops": None, "voice": VOICE, "model_version": MODEL, "created": None}
    if missing:
        man_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"Manifest: added {len(missing)} clips that were on disk but not listed")
    if not todo:
        print("Nothing left to record.")
        return
    m = MacMaya(voice=VOICE)
    todo.sort(key=lambda c: (c["lang"], len(c["text"])))
    by_key = {c["key"]: c for c in todo}
    exp_audio = sum(m.expected_audio_s(c["text"], c["lang"]) for c in todo)
    print(f"Recording {len(todo)} clips (~{hms(exp_audio)} audio, est. {hms(exp_audio / MAC_RTF)})", flush=True)
    t0, done, n, caps = time.time(), 0.0, 0, 0
    try:
        for k, wav, info in m.synth_many(((c["key"], c["text"], c["lang"]) for c in todo), batch=a.batch):
            c = by_key[k]
            to_mp3(wav, path_of(k))
            manifest["clips"][k] = {"file": f"tts/{k[:2]}/{k}.mp3", "text": c["text"], "language": TTS_LANG[c["lang"]],
                                    "lab": c["lab"], "used_in": c["used_in"], "duration_s": info["audio_s"],
                                    "stops": info["stops"], "voice": VOICE, "model_version": MODEL,
                                    "created": dt.datetime.now().isoformat(timespec="seconds")}
            n += 1
            done += info["audio_s"]
            if "cap" in info["stops"]:
                caps += 1
            if n % 10 == 0 or n == len(todo):
                tmp = man_path.with_suffix(".tmp")
                tmp.write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
                os.replace(tmp, man_path)
            el = time.time() - t0
            rate = done / el if el else MAC_RTF
            print(f"[{n}/{len(todo)}] {c['lang']} {info['audio_s']:.1f}s {'CAP ' if 'cap' in info['stops'] else ''}"
                  f"| speed {rate:.2f}x | left ~{hms(max(0, exp_audio - done) / max(rate, 1e-6))} | {c['text'][:60]}", flush=True)
    except KeyboardInterrupt:
        print(f"\nStopped after {n} clips; re-run to continue.")
    finally:
        tmp = man_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, man_path)
    el = time.time() - t0
    print(f"\nDone: {n} clips, {hms(done)} audio in {hms(el)}. Hit length cap: {caps}. Output: {out / 'tts'}")
    import build_audio_map
    build_audio_map.main()


if __name__ == "__main__":
    main()
