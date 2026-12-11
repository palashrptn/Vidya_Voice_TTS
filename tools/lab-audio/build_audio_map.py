#!/usr/bin/env python3
"""Write backend/lab's_voice/audio-map.json: which pre-recorded clip belongs to which lab, experiment,
step and language, and where it is stored. Read it with backend/lab's_voice/AUDIO-MAP.md.

Built from what is already on disk, so it is always true to the recordings:
    lines.json (+ manifest.json)                 science labs: chemistry, physics, maths, biology
    english/lines.json (+ english/manifest.json)  English lab

    .venv/bin/python build_audio_map.py           (generate_clips.py / generate_english.py run it at the end)
"""
from __future__ import annotations

import datetime as dt
import json
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
VOICE_DIR = ROOT / "backend" / "lab's_voice"
VOICE, MODEL = "Charvi", "maya2-native-1.0"
TTS_LANG = {"en": "english", "hi": "hindi", "mr": "marathi"}


def load(p: Path, default):
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else default


def science():
    rows = load(VOICE_DIR / "lines.json", [])
    clips = load(VOICE_DIR / "manifest.json", {"clips": {}})["clips"]
    tts = VOICE_DIR / "tts"
    labs: dict = {}
    for r in rows:
        lab = labs.setdefault(r["lab"], {"experiments": defaultdict(lambda: defaultdict(dict)), "keys": set()})
        parts = []
        for s in r["sentences"]:
            k = s["key"]
            f = f"tts/{k[:2]}/{k}.mp3"
            rec = (tts / k[:2] / f"{k}.mp3").exists()
            lab["keys"].add((k, rec))
            parts.append({"key": k, "blob": f, "text": s["text"], "recorded": rec,
                          "duration_s": clips.get(k, {}).get("duration_s")})
        lab["experiments"][r["experiment"]][str(r["step"])][r["lang"]] = {"line": r["text"], "clips": parts}
    out = {}
    for name, lab in sorted(labs.items()):
        total = len({k for k, _ in lab["keys"]})
        done = len({k for k, rec in lab["keys"] if rec})
        exps = {e: {st: dict(langs) for st, langs in sorted(steps.items(), key=lambda x: int(x[0]))}
                for e, steps in sorted(lab["experiments"].items())}
        out[name] = {"kind": "hash", "status": "complete" if done == total else ("partial" if done else "not recorded"),
                     "clips_total": total, "clips_recorded": done, "experiments": len(exps),
                     "audio_minutes": round(sum(c.get("duration_s") or 0 for k, c in clips.items()
                                                if c.get("lab") == name) / 60, 1),
                     "by_experiment": exps}
    return out


def english():
    rows = load(VOICE_DIR / "english" / "lines.json", [])
    if not rows:
        return None
    man = load(VOICE_DIR / "english" / "manifest.json", {"lines": {}})["lines"]
    audio = VOICE_DIR / "english" / "audio"
    groups: dict = defaultdict(dict)
    done = 0
    for r in rows:
        rec = (audio / f"{r['id']}.mp3").exists()
        done += rec
        groups[f"{r['source']}/{r['activity']}"][r["id"]] = {
            "file": f"english-studio/audio/{r['id']}.mp3", "text": r["text"],
            "spoken": man.get(r["id"], {}).get("spoken"), "speaker": r["speaker"], "recorded": rec,
            "duration_s": man.get(r["id"], {}).get("duration_s")}
    return {"kind": "line-id", "status": "complete" if done == len(rows) else ("partial" if done else "not recorded"),
            "lines_total": len(rows), "lines_recorded": done, "by_activity": dict(sorted(groups.items()))}


def main():
    labs = science()
    eng = english()
    if eng:
        labs["english"] = eng
    doc = {
        "about": "Pre-recorded Vidya voice clips for the VidyaNX labs, classes 9-12. How to use: AUDIO-MAP.md.",
        "voice": VOICE, "model_version": MODEL, "format": "mp3, 64 kbps mono, 24 kHz",
        "generated": dt.datetime.now().isoformat(timespec="seconds"),
        "lookup": {
            "hash": {
                "labs": [n for n, l in labs.items() if l["kind"] == "hash"],
                "key": "sha256(`${normalizeText(sentence)}|Charvi|${english|hindi|marathi}|maya2-native-1.0|mp3`) "
                       "= tts-pipeline.ts cacheKey()",
                "blob": "container tts-audio, path tts/<first 2 chars of key>/<key>.mp3",
                "note": "a lab line can be several sentences: play its clips in the listed order"},
            "line-id": {
                "labs": ["english"] if eng else [],
                "file": "frontend/src/modules/english-studio/audio/<line id>.mp3 (bundled with the frontend, not Blob)"},
        },
        "summary": {n: {k: v for k, v in l.items() if not k.startswith("by_")} for n, l in labs.items()},
        "labs": labs,
    }
    out = VOICE_DIR / "audio-map.json"
    tmp = out.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(out)
    # one file per lab that has recordings, e.g. chemistry-audio-map.json
    for n, l in labs.items():
        if l["status"] == "not recorded":
            continue
        one = {**{k: doc[k] for k in ("voice", "model_version", "format", "generated")}, "lab": n,
               "about": f"Pre-recorded Vidya voice clips for the {n} lab, classes 9-12. How to use: AUDIO-MAP.md.",
               "lookup": doc["lookup"][l["kind"]], "summary": doc["summary"][n], n: l}
        p1 = VOICE_DIR / f"{n}-audio-map.json"
        p1.write_text(json.dumps(one, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"Wrote {p1}")
    for n, s in doc["summary"].items():
        got, tot = (s.get("clips_recorded"), s.get("clips_total")) if s["kind"] == "hash" else (s["lines_recorded"], s["lines_total"])
        print(f"{n:10s} {s['status']:13s} {got}/{tot}")
    print(f"Wrote {out}")


if __name__ == "__main__":
    main()
