#!/usr/bin/env python3
"""Write lab-audio-output/AUDIO_INDEX.md: which audio file belongs to which tutorial step and sentence.

    python3 make_audio_index.py [--lab maths]

Reads backend/lab's_voice/lines.json (tutorial -> step -> language -> sentences, with cache keys),
lab-audio-output/tts-manifest.json (durations), upload-list.txt and qa-listen-list.json (status).
"""
import argparse
import collections
import datetime as dt
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "lab-audio-output"
LANG = {"en": "English", "hi": "Hindi", "mr": "Marathi"}


def load_json(p, default):
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else default


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--lab", default="maths")
    a = ap.parse_args()

    lines = [r for r in load_json(ROOT / "backend/lab's_voice/lines.json", []) if r["lab"] == a.lab]
    man = {e["path"]: e for e in load_json(OUT / "tts-manifest.json", {"files": []})["files"]}
    upload = set((OUT / "upload-list.txt").read_text().split()) if (OUT / "upload-list.txt").exists() else set()
    qa = load_json(OUT / "qa-listen-list.json", {"capped": [], "outliers": []})
    capped, outliers = set(qa["capped"]), set(qa["outliers"])

    def status(path):
        if not (OUT / path).exists():
            return "not generated"
        s = "**upload**" if path in upload else "live (Azure makes it)"
        if path in capped:
            s += ", garbled (length cap)"
        elif path in outliers:
            s += ", odd length"
        return s

    cell = lambda t: t.replace("|", "\\|").replace("\n", " ")

    # tutorial -> step -> [rows in en, hi, mr order]
    tut = collections.OrderedDict()
    for r in lines:
        tut.setdefault(r["experiment"], {"classes": r.get("classes", ""), "steps": collections.OrderedDict()})
        tut[r["experiment"]]["steps"].setdefault(r["step"], []).append(r)

    uniq = {}
    for r in lines:
        for s in r["sentences"]:
            uniq[f"tts/{s['key'][:2]}/{s['key']}.mp3"] = r["lang"]
    n_up = sum(1 for p in uniq if p in upload)
    audio = sum(man[p]["duration_s"] for p in uniq if p in man)

    md = [f"# {a.lab.capitalize()} Lab audio index", "",
          f"Generated {dt.date.today().isoformat()}. Voice **Charvi**, model **maya2-native-1.0**, MP3 64 kbps, 24 kHz.", "",
          "## How files are named", "",
          "Every sentence Vidya says is one MP3. The file name is the backend's cache key:", "",
          "```", "tts/<first 2 chars of key>/<key>.mp3",
          "key = sha256(\"<sentence>|Charvi|<english|hindi|marathi>|maya2-native-1.0|mp3\")", "```", "",
          "The same path is used in the Azure Blob container `tts-audio`, so the app finds the clip as a cache hit. "
          "A sentence used in several steps has one file.", "",
          "## Status", "",
          "| Status | Meaning |", "|---|---|",
          "| **upload** | Correct clip, in `upload-list.txt`; upload with `backend/upload-lab-audio.js` |",
          "| live (Azure makes it) | Mac clip made without Maya's text normaliser; not uploaded, the live service generates it on first play |",
          "| garbled / odd length | Flagged by the quality check (`qa-listen-list.json`) |", "",
          "## Summary", "",
          "| | |", "|---|---|",
          f"| Tutorials | {len(tut)} |",
          f"| Steps (all languages) | {len(lines)} |",
          f"| Unique audio files | {len(uniq)} ({', '.join(f'{LANG[l]} {c}' for l, c in sorted(collections.Counter(uniq.values()).items()))}) |",
          f"| Total audio | {audio / 60:.0f} min |",
          f"| Ready to upload | {n_up} |",
          f"| Left to the live service | {len(uniq) - n_up} |", "",
          "## Tutorials", ""]
    md += [f"- [{e}](#{e}) ({t['classes']}, {len(t['steps'])} steps)" for e, t in tut.items()]
    for e, t in tut.items():
        md += ["", f"## {e}", "", f"Classes: {t['classes'] or '-'}"]
        for step, rows in t["steps"].items():
            md += ["", f"### Step {step}", "", "| Lang | Sentence | Audio file | Sec | Status |", "|---|---|---|---|---|"]
            for r in sorted(rows, key=lambda r: list(LANG).index(r["lang"])):
                for s in r["sentences"]:
                    p = f"tts/{s['key'][:2]}/{s['key']}.mp3"
                    sec = f"{man[p]['duration_s']:.1f}" if p in man else "-"
                    md.append(f"| {LANG[r['lang']]} | {cell(s['text'])} | [{s['key'][:12]}…]({p}) | {sec} | {status(p)} |")

    dest = OUT / "AUDIO_INDEX.md"
    dest.write_text("\n".join(md) + "\n", encoding="utf-8")
    print(f"wrote {dest}: {len(tut)} tutorials, {len(lines)} steps, {len(uniq)} files ({n_up} to upload)")


if __name__ == "__main__":
    main()
