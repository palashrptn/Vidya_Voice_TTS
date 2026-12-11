# Chemistry lab: pre-recorded Vidya audio and how the backend finds it

The **Chemistry lab** (`frontend/src/modules/chemistry-virtual-lab`) tutorial lines for **classes 9–12** are
pre-recorded in Vidya's voice, Charvi (Maya2, `maya2-native-1.0`), in **English, Hindi and Marathi**.

| | |
|---|---|
| Lab | Chemistry (classes 9–12, the app's own `presetIdsForClass` list) |
| Experiments | 32 |
| Clips | **703**: 234 English, 234 Hindi, 235 Marathi (all recorded, none cut off) |
| Audio | 56 minutes, 27 MB, MP3 64 kbps mono 24 kHz |
| Recorded | 10 Dec 2026 on a Mac GPU |
| Map | **`chemistry-audio-map.json`** |

## Files for the Chemistry lab

| File | What it is |
|---|---|
| `chemistry-audio-map.json` | **The Chemistry map.** Experiment → step → language → the clips to play, in order. |
| `tts/<xx>/<key>.mp3` | The 703 Chemistry clips, uploaded to Blob (container `tts-audio`) under the same paths. |
| `manifest.json` | Clip key → text, language, lab (`chemistry`), where it is used (`chemistry/<experiment>/<step>`), duration. |
| `lines.json` | Every lab line split into sentences with their keys (the map is built from it). |

`chemistry-audio-map.json` is rebuilt automatically after each recording run, or by hand with
`tools/lab-audio/build_audio_map.py`.

## How the backend finds a Chemistry clip (no new code)

When Vidya speaks a Chemistry tutorial step, the frontend sends the line to `POST /labs/vidya/speech`, and the
backend looks every sentence up by hash before it calls the TTS service (`labs/vidya-voice/tts-pipeline.ts`).
The Chemistry clips are named with that same hash:

```ts
key  = cacheKey(sentence, language)   // sha256(`${normalizeText(sentence)}|Charvi|${language}|maya2-native-1.0|mp3`)
path = blobPath(key)                  // tts/<key.slice(0, 2)>/<key>.mp3   in the Blob container tts-audio
```

- `language` is `english`, `hindi` or `marathi`.
- The voice must stay **`Charvi`** and the model version **`maya2-native-1.0`** in the TTS config. If either
  changes, every key changes and no Chemistry clip will be found.
- `sentence` is exactly what the backend already receives. The keys were made with the repo's own functions:
  the Chemistry tutorial text (`tutorial/scripts.ts` + `tx`), `speakableText`, the frontend sentence split, then
  the backend's `cleanSpeechText` and `splitSentences`.
- If a Chemistry line's text changes, its hash changes. That sentence is spoken live, and the old clip is unused.

So the backend does not need the map to play Chemistry audio: the lookup is the cache it already has. Use the
map for checks, reports, or preloading a step's clips:

```jsonc
// chemistry-audio-map.json → chemistry.by_experiment["act-ammonium-test"]["1"]["hi"]
{
  "line": "ट्राइपॉड के नीचे बर्नर; पीछे अमोनियम क्लोराइड और NaOH; आगे परखनली और माचिस।",
  "clips": [   // play in this order (a long line can be several sentences)
    { "key": "2dbe2cf9…4bd0466", "blob": "tts/2d/2dbe2cf9…4bd0466.mp3",
      "text": "ट्राइपॉड के नीचे बर्नर; …", "recorded": true, "duration_s": 6.4 }
  ]
}
```

## Required backend fix before Chemistry clips play with the GPU off

`labs/vidya-speech/vidya-speech.service.ts` → `speak()` answers 503 "voice unavailable" when TTS isn't
configured (`!this.charvi || !ttsConfigured()`) **before** looking in the cache. With the GPU scaled to zero or
`TTS_BASE_URL` unset, a pre-recorded Chemistry clip would never be served. Look in the cache first:

```ts
// in speak(), after `text` is validated and before the ttsConfigured() check:
const cached = await this.cachedClip(text, rawLang);   // cacheKey + Redis, then Blob blobPath(key), per sentence
if (cached) return cached;
if (!this.charvi || !ttsConfigured()) throw voiceUnavailable(rawLang);
```

`cachedClip` should use the same `cacheKey` / `blobPath` / `TtsCache` the pipeline already uses
(`tts-pipeline.ts`, `tts-stores.ts`), and return a clip only when every sentence of `text` is found.

## Chemistry experiments covered

Steps per experiment, and clips across English, Hindi and Marathi. The column adds up to 711, not 703,
because 8 short sentences (such as "There!") are the same clip in more than one experiment.

| Experiment | Steps | Clips |
|---|---|---|
| act-ammonium-test | 4 | 18 |
| act-carbonate-acid | 4 | 15 |
| act-cold-dissolving | 3 | 12 |
| act-copper-ammine | 4 | 15 |
| act-dichromate-chromate | 4 | 18 |
| act-indicators-acid-base | 4 | 18 |
| act-kmno4-dilution | 4 | 21 |
| act-quicklime-water | 4 | 18 |
| act-solution-suspension-colloid | 4 | 27 |
| act-starch-iodine | 3 | 12 |
| barium-sulphate | 4 | 18 |
| benedicts-glucose | 7 | 33 |
| burning-magnesium | 6 | 33 |
| co2-limewater | 6 | 33 |
| copper-sulphate-heat | 6 | 21 |
| displacement | 4 | 15 |
| flame-test | 8 | 45 |
| golden-rain | 3 | 9 |
| halide-tests | 5 | 15 |
| hydrogen-pop | 6 | 24 |
| iodine-redox | 5 | 24 |
| neutralisation | 6 | 33 |
| neutralisation-enthalpy | 6 | 30 |
| oxygen-prep | 7 | 36 |
| permanganate-redox | 3 | 12 |
| peroxide-catalysis | 7 | 33 |
| potassium-fire | 3 | 12 |
| rainbow | 4 | 12 |
| sodium-water | 3 | 15 |
| thiocyanate-equilibrium | 7 | 33 |
| thiosulphate-rate | 6 | 30 |
| titration | 5 | 21 |

## Other labs

Audio for **Physics, Maths, Biology and English is made by another team** and will be delivered separately.
This folder covers the Chemistry lab only.

For the delivered audio to play with no code change, it needs the same naming rules:

- **Physics, Maths, Biology:** `tts/<xx>/<key>.mp3`, with `key` = the same `cacheKey(sentence, language)` and the voice
  and model version the backend's TTS config uses (here `Charvi` / `maya2-native-1.0`). Clips under any other name or
  key are never found.
- **English:** `frontend/src/modules/english-studio/audio/<line id>.mp3` (bundled with the frontend, not Blob).

When the files arrive, put them in this folder the same way and run `tools/lab-audio/build_audio_map.py`. It then
writes `<lab>-audio-map.json` for each delivered lab, and `audio-map.json` for all labs together.
