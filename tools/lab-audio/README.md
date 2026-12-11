# Pre-recording Vidya's lab voice

How to turn the fixed lines Vidya speaks in the VidyaNX virtual labs into MP3 files ahead of time, so students hear them instantly from cache, without waiting on the GPU.

The process runs on a Mac with Apple silicon, using the Mac's GPU. It uses the same model (Maya2-native), the same voice (Charvi), the same sampling rules and the same MP3 format as the production TTS service on Azure.

## How it works

```
VidyaNX repo (read-only)                       this project
────────────────────────                       ────────────────────────────────────────────
lab tutorial scripts  ──►  tools/lab-lines  ──►  backend/lab's_voice/lines.json  (what to say)
(+ hi / mr text)           extract + select                  │
                                                             ▼
                                               tools/lab-audio/generate_clips.py  (Mac GPU)
                                                             │
                                                             ▼
                                               backend/lab's_voice/tts/<xx>/<hash>.mp3
                                               backend/lab's_voice/manifest.json
                                                             │
                                                             ▼  (manual upload)
                                               Azure Blob, container tts-audio → app plays from cache
```

**Why the file names are hashes.** The VidyaNX backend caches every sentence it speaks as
`tts/<first 2 characters>/<sha256>.mp3`. The hash is `sha256(sentence|Charvi|english/hindi/marathi|maya2-native-1.0|mp3)`.

The extractor cleans and splits the text with the app's **own** functions:
- `speakableText`
- frontend sentence splitting, which merges any sentence shorter than 18 characters into the next one
- backend `splitSentences`

So every file is named exactly as the app requests it, and uploaded clips play with **no code change**.

## Folders

| Path | Contents |
|---|---|
| `tools/lab-lines/` | Extracts the lines from the VidyaNX repo (`extract.ts`, `build.mjs`) and selects which to record (`select.mjs`) |
| `tools/lab-audio/` | The Mac generator: `maya_mac.py` (engine), `generate_clips.py` (lab clips), `generate_lab_audio.py` (CSV lessons, readable names) |
| `tools/maya2-native-src/` | Maya engine source, pinned (not in git; see setup) |
| `backend/lab's_voice/` | Line lists to review (`lines-to-record.csv`, `sentences-to-record.csv`, `lines.json`) and the generated `tts/` audio and `manifest.json` |

## One-time setup

Requirements: an Apple-silicon Mac (tested on an M1 Pro with 16 GB), Python 3.11, Node 20+, ffmpeg (`brew install ffmpeg`), and about 8 GB of free disk.

```bash
cd "/Users/macbook/Documents/vidya's-audio/tools"

# 1. Maya engine source at the same commit as the Azure image
git clone https://github.com/MayaResearch/maya2-native maya2-native-src
git -C maya2-native-src checkout c6b376868e268551d065c4206193e96257bef4a1

# 2. Python environment
python3.11 -m venv lab-audio/.venv
lab-audio/.venv/bin/pip install "torch==2.8.0" "torchaudio==2.8.0" "transformers==5.6.2" \
  "tokenizers>=0.22,<0.23" "numpy>=2.0" "scipy>=1.13" "soundfile>=0.12" \
  "huggingface_hub>=1.0" "safetensors>=0.6" "pyyaml>=6.0"
lab-audio/.venv/bin/pip install --no-deps -e maya2-native-src

# 3. Model weights (~6 GB, downloaded once into ~/.cache/huggingface)
lab-audio/.venv/bin/python -c "from maya3.hub import resolve; \
  resolve('maya-research/maya2-native', revision='87a83efdd6551e038246b6b37836a6264713eec3')"

# 4. Line extractor (esbuild only; it never writes to the VidyaNX repo)
cd lab-lines && npm install
```

## Step 1: extract the lines from the VidyaNX repo

Run this again whenever lab text changes in the repo.

```bash
cd "/Users/macbook/Documents/vidya's-audio/tools/lab-lines"
node build.mjs /Users/macbook/Documents/demo/VidyaNX     # bundles the repo's own code (read-only)
node dist/extract.cjs > lines.all.json                   # every tutorial line, all labs, en/hi/mr
```

What is extracted: the tutorial step lines of four labs.

| Lab | Source in the VidyaNX repo |
|---|---|
| Chemistry | `chemistry-virtual-lab/tutorial/scripts/` |
| Physics | `physics_virtual_lab/data/tutorials.ts`, with hi/mr in `tutorial/captionsHiMr.ts` |
| Maths | `maths_virtual_lab/tutorials/`, with hi/mr in `tutorials/tutorialText.ts` |
| Biology | `bioVl/demo/scripts.ts` and `bioVl/vidya/lines/` |

What is **not** pre-recorded: AI answers, "Analyse my practical", and lines containing a student's name or live readings. The app keeps generating those live.

## Step 2: choose what to record

```bash
node select.mjs        # writes the review files into backend/lab's_voice/
```

Current selection: **Class 9–12 only**.

- **Chemistry, Physics and Biology:** what a Class 9–12 student sees, using the app's own class rules (`presetIdsForClass`, `lockForClass`, `demoIdsForClass`).
- **Maths:** tutorials whose whole class range is within 9–12.

To change the selection, edit `keep()` in `select.mjs` and run it again. Then review `backend/lab's_voice/lines-to-record.csv` in Excel.

## Step 3: estimate the time

```bash
cd "/Users/macbook/Documents/vidya's-audio/tools/lab-audio"
HF_HUB_OFFLINE=1 .venv/bin/python generate_clips.py --lab chemistry --estimate
```

The Mac produces about **1 hour of audio per 2.5 hours** (0.4× real time, 8 sentences decoded together).

| Selection (Class 9–12) | Clips | Audio | Mac time |
|---|---|---|---|
| Chemistry | 703 | 0.7 h | ~1.8 h |
| Physics | 1,367 | 1.1 h | ~2.7 h |
| Maths | 2,405 | 2.1 h | ~5.3 h |
| Biology | 2,226 | 1.7 h | ~4.2 h |
| All four | 6,701 | 5.6 h | ~14 h |

## Step 4: generate

```bash
cd "/Users/macbook/Documents/vidya's-audio/tools/lab-audio"
HF_HUB_OFFLINE=1 caffeinate -i .venv/bin/python generate_clips.py --lab chemistry > chemistry-run.log 2>&1 &
tail -f chemistry-run.log          # progress, speed and time left
```

- **Which labs:** `--lab` takes `chemistry`, `physics`, `maths`, `biology`, or a comma list. Leave it out for everything in `lines.json`.
- **Keep it awake and plugged in.** `caffeinate -i` stops the Mac from sleeping, but keep it on power.
- **Resumable.** Ctrl+C or a crash is safe: run the same command again and finished clips are skipped.
- **Quick test first:** `--limit 8 --out /tmp/cliptest` records 8 clips into a throwaway folder.

## Step 5: check the result

- **Count the files.** The number of `.mp3` files under `backend/lab's_voice/tts/` should equal the clip count from step 3:
  ```bash
  find "/Users/macbook/Documents/vidya's-audio/backend/lab's_voice/tts" -name "*.mp3" | wc -l
  ```
- **Check for runaway clips.** The log ends with `Hit length cap: N`, which should be 0. A capped clip is listed with `CAP` in the log. Delete that file and run step 4 again to re-record it.
- **Spot-listen.** `manifest.json` maps each file to its text, language and the experiment/step that uses it. Play a few per language.

## Step 6: upload to Azure Blob (run it yourself)

```bash
az storage blob upload-batch --account-name <storage-account> --auth-mode login \
  -d tts-audio -s "/Users/macbook/Documents/vidya's-audio/backend/lab's_voice" \
  --pattern "tts/*" --content-type audio/mpeg \
  --content-cache-control "public, max-age=31536000, immutable"
```

Clips are uploaded to the same `tts/<xx>/<hash>.mp3` paths, which is where the backend looks. Because a hash changes whenever the text changes, the files can be cached forever (`immutable`).

**Required backend fix (VidyaNX repo).** `backend/src/modules/labs/vidya-speech/vidya-speech.service.ts` currently answers "voice unavailable" (503) when the TTS service isn't configured, **before** checking the cache. It must check the Redis/Blob cache first; otherwise pre-recorded clips won't play while the GPU is off.

## English lab (different from the science labs)

The English lab (`frontend/src/modules/english-studio`) does not use hash names or Blob. It plays a
line from `english-studio/audio/<line id>.mp3` whenever that file is in the folder (`audio/lineAudio.ts`
picks up every `*.mp3` there when the app is built). No backend change is needed.

Classes: the English lab is for classes 5–12, and none of its lines is limited to classes 5–8, so
all 1,285 lines are heard by classes 9–12 (1,048 studio lines + 237 English Town lines).

```bash
# 1. extract (the app's own content; world-lines.csv in the repo is out of date, so it is not used)
cd tools/lab-lines
node build.mjs /Users/macbook/Documents/demo/VidyaNX extract-english
node dist/extract-english.cjs > "../../backend/lab's_voice/english/lines.json"

# 2. check how numbers and codes will be said ("6E 5321" -> "six E, five three two one")
cd ../lab-audio
.venv/bin/python generate_english.py --show-spoken
.venv/bin/python generate_english.py --estimate        # ~2h 35m for all 1,285 lines

# 3. generate (never while another generator is running)
caffeinate -i .venv/bin/python generate_english.py     # --only town,cafe,... / --limit N to test
```

Output: `backend/lab's_voice/english/audio/<line id>.mp3` and `manifest.json` (text, spoken form,
duration). To ship: copy `audio/*.mp3` into `frontend/src/modules/english-studio/audio/` in the
VidyaNX repo and build. Every line is in Charvi's voice, including the characters Vidya plays.

## When lab text changes

1. Re-run step 1 and step 2.
2. Re-run step 4. Only new or changed sentences have new hashes, so only they are recorded; existing clips are reused.
3. Upload again with step 6. Old clips are harmless and can stay.

## Other notes

- **Physics Hindi/Marathi are drafts.** They are marked "DRAFT, to be checked" in the VidyaNX code. If they are corrected later, the changed lines get new hashes and are simply recorded again.
- **Why fp16 on the Mac.** The backbone runs in fp16 because bf16 is very slow on M1 (700 ms vs 71 ms per step). Output was checked against bf16: same durations, natural stops and normal loudness.
- **Readable file names instead of hashes.** `generate_lab_audio.py --input lessons.csv` writes `labs/<experiment>/<language>/<step>.mp3` from a CSV of your own lines (see `lessons.sample.csv`). The app does not read that layout; use it only for content outside the labs.
- **Faster option.** The same clips can be rendered on the Azure T4 (about 6× faster) with `backend/prerender.js` against the deployed service.
