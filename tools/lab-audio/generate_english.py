#!/usr/bin/env python3
"""Record the English lab's lines (VidyaNX frontend/src/modules/english-studio) with Maya2 (Charvi)
on this Mac, under the EXACT names the English lab looks for:

    <out>/audio/<line id>.mp3        e.g. audio/sit.restaurant.ravi.greet.mp3
    <out>/manifest.json              id -> text, what was spoken, duration

Unlike the science labs (hash-named clips in Blob), the English lab plays a line from
english-studio/audio/<line id>.mp3 when the file is there (audio/lineAudio.ts finds every *.mp3
in that folder at build time). So: copy <out>/audio/*.mp3 into
frontend/src/modules/english-studio/audio/ in the VidyaNX repo and build. No backend change.

The line list comes from tools/lab-lines (extract-english.ts), read from the app's own content:

    cd tools/lab-lines && node build.mjs /path/to/VidyaNX extract-english \\
        && node dist/extract-english.cjs > "../../backend/lab's_voice/english/lines.json"

Every line is in Vidya's voice (Charvi), including the characters she plays (Ravi the waiter, etc.).
Numbers and codes are said as words ("6E 5321" -> "six E, five three two one"); the file keeps the
line's id, and the manifest keeps both the text and what was spoken.

    .venv/bin/python generate_english.py --estimate
    caffeinate -i .venv/bin/python generate_english.py

Resumable: files already on disk are skipped. Ctrl+C is safe.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import time
from pathlib import Path

from generate_lab_audio import to_mp3, hms, MAC_RTF

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DIR = ROOT / "backend" / "lab's_voice" / "english"
VOICE, MODEL = "Charvi", "maya2-native-1.0"

# ── numbers and codes as words ────────────────────────────────────────────────
ONES = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen " \
       "sixteen seventeen eighteen nineteen".split()
TENS = "_ _ twenty thirty forty fifty sixty seventy eighty ninety".split()
DIGIT = dict(zip("0123456789", ONES[:10]))


def words(n: int) -> str:
    """Indian English: 479 -> four hundred and seventy-nine, 140000 -> one lakh forty thousand."""
    if n < 20:
        return ONES[n]
    if n < 100:
        return TENS[n // 10] + ("" if n % 10 == 0 else "-" + ONES[n % 10])
    if n < 1000:
        rest = n % 100
        return ONES[n // 100] + " hundred" + ("" if rest == 0 else " and " + words(rest))
    for size, name in ((10_000_000, "crore"), (100_000, "lakh"), (1000, "thousand")):
        if n >= size:
            rest = n % size
            return words(n // size) + " " + name + ("" if rest == 0 else (" and " if rest < 100 else " ") + words(rest))
    return str(n)


def digits(s: str) -> str:
    return " ".join(DIGIT[c] for c in s)


def letters(s: str) -> str:
    return " ".join(s)


def spoken(text: str) -> str:
    t = text
    # flight numbers: "6E 5321", "AI 655" -> letters and single digits
    t = re.sub(r"\b(6E|AI) (\d{3,4})\b", lambda m: f"{letters(m[1]).replace('6', 'six')}, {digits(m[2])}", t)
    # long numbers (PNR, phone): digit by digit
    t = re.sub(r"\b\d{6,}\b", lambda m: digits(m[0]), t)
    # times: 10:40 -> ten forty, 5:05 -> five oh five, 9:00 -> nine o'clock
    def clock(m):
        h, mi = int(m[1]), int(m[2])
        return f"{words(h)} o'clock" if mi == 0 else f"{words(h)} {'oh ' + ONES[mi] if mi < 10 else words(mi)}"
    t = re.sub(r"\b(\d{1,2}):(\d{2})\b", clock, t)
    # "10 a.m." -> "ten A M" (keeping the full stop when "a.m." ended the sentence)
    t = re.sub(r"\b(a|p)\.m\.(?=$|\s+[A-Z])", lambda m: f"{m[1].upper()} M.", t)
    t = re.sub(r"\b(a|p)\.m\.", lambda m: f"{m[1].upper()} M", t)
    # room numbers: Room 305 -> three oh five
    t = re.sub(r"\b(Room|room) (\d{3,4})\b", lambda m: f"{m[1]} " + " ".join("oh" if c == "0" else DIGIT[c] for c in m[2]), t)
    # seat / coach codes: 12A -> twelve A, S4 -> S four
    t = re.sub(r"\b(\d{1,3})([A-Z])\b", lambda m: f"{words(int(m[1]))} {m[2]}", t)
    t = re.sub(r"\b([A-Z])(\d{1,3})\b", lambda m: f"{m[1]} {words(int(m[2]))}", t)
    # 10-digit -> ten-digit; any other number -> words
    t = re.sub(r"\b\d{1,5}\b", lambda m: words(int(m[0])), t)
    # short all-capital abbreviations are spelt out: UPI, ID, QR, TV, IPL, AI, PNR, MS
    t = re.sub(r"\b[A-Z]{2,4}\b", lambda m: letters(m[0]), t)
    t = t.replace("…", "...")
    return " ".join(t.split())


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dir", default=str(DEFAULT_DIR), help="folder with lines.json; audio/ and manifest.json go here")
    ap.add_argument("--only", help="comma list of sources/activities: studio,town,arena,situations,cafe,school,...")
    ap.add_argument("--limit", type=int, help="record at most N lines (testing)")
    ap.add_argument("--batch", type=int, default=8)
    ap.add_argument("--estimate", action="store_true")
    ap.add_argument("--show-spoken", action="store_true", help="print every line whose spoken form differs, then stop")
    a = ap.parse_args()

    base = Path(a.dir)
    rows = json.loads((base / "lines.json").read_text(encoding="utf-8"))
    if a.only:
        keep = {x.strip() for x in a.only.split(",")}
        rows = [r for r in rows if r["source"] in keep or r["activity"] in keep]
    for r in rows:
        r["spoken"] = spoken(r["text"])
    if a.show_spoken:
        for r in rows:
            if r["spoken"] != r["text"]:
                print(f"{r['id']}\n   {r['text']}\n-> {r['spoken']}")
        return

    path_of = lambda r: base / "audio" / f"{r['id']}.mp3"
    todo = [r for r in rows if not path_of(r).exists()]
    print(f"Lines: {len(rows)} total, {len(rows) - len(todo)} done, {len(todo)} to record")
    if a.limit:
        todo = todo[: a.limit]
    if a.estimate:
        import maya_mac  # noqa: F401  (puts the Maya source on sys.path)
        import s2_serve_controls as S
        from maya_mac import MAYA_SRC, FRAME, SR
        prior = S.load_prior(str(MAYA_SRC / "configs/text_frames_prior.json"))
        audio = sum(S.expected_frames(prior, "en", len(r["spoken"]))[0] for r in todo) * FRAME / SR
        print(f"Estimated audio {hms(audio)}, time on this Mac ~{hms(audio / MAC_RTF)}")
        return

    man_path = base / "manifest.json"
    manifest = json.loads(man_path.read_text(encoding="utf-8")) if man_path.exists() else {"lines": {}}

    def save():
        tmp = man_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, man_path)

    def entry(r, dur, stops, created):
        return {"file": f"audio/{r['id']}.mp3", "text": r["text"], "spoken": r["spoken"], "source": r["source"],
                "activity": r["activity"], "speaker": r["speaker"], "duration_s": dur, "stops": stops,
                "voice": VOICE, "model_version": MODEL, "created": created}

    # files on disk but missing from the manifest (a run killed between saves): add them back
    import subprocess
    missing = [r for r in rows if path_of(r).exists() and r["id"] not in manifest["lines"]]
    for r in missing:
        dur = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                              str(path_of(r))], capture_output=True, text=True).stdout.strip()
        manifest["lines"][r["id"]] = entry(r, round(float(dur or 0), 2), None, None)
    if missing:
        save()
        print(f"Manifest: added {len(missing)} lines that were on disk but not listed")
    if not todo:
        print("Nothing left to record.")
        return

    from maya_mac import MacMaya
    m = MacMaya(voice=VOICE)
    todo.sort(key=lambda r: len(r["spoken"]))
    by_id = {r["id"]: r for r in todo}
    exp_audio = sum(m.expected_audio_s(r["spoken"], "en") for r in todo)
    print(f"Recording {len(todo)} lines (~{hms(exp_audio)} audio, est. {hms(exp_audio / MAC_RTF)})", flush=True)
    t0, done, n, caps = time.time(), 0.0, 0, 0
    try:
        for k, wav, info in m.synth_many(((r["id"], r["spoken"], "en") for r in todo), batch=a.batch):
            r = by_id[k]
            to_mp3(wav, path_of(r))
            manifest["lines"][k] = entry(r, info["audio_s"], info["stops"], dt.datetime.now().isoformat(timespec="seconds"))
            n += 1
            done += info["audio_s"]
            caps += "cap" in info["stops"]
            if n % 10 == 0 or n == len(todo):
                save()
            el = time.time() - t0
            rate = done / el if el else MAC_RTF
            print(f"[{n}/{len(todo)}] {info['audio_s']:.1f}s {'CAP ' if 'cap' in info['stops'] else ''}"
                  f"| speed {rate:.2f}x | left ~{hms(max(0, exp_audio - done) / max(rate, 1e-6))} | {k} | {r['spoken'][:50]}",
                  flush=True)
    except KeyboardInterrupt:
        print(f"\nStopped after {n} lines; re-run to continue.")
    finally:
        save()
    print(f"\nDone: {n} lines, {hms(done)} audio in {hms(time.time() - t0)}. Hit length cap: {caps}. "
          f"Output: {base / 'audio'}")
    import build_audio_map
    build_audio_map.main()


if __name__ == "__main__":
    main()
