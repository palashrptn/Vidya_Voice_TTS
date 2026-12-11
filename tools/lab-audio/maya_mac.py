"""Maya2-native on an Apple-silicon Mac GPU (MPS), for OFFLINE pre-rendering.

The production engine (maya3.engine) needs CUDA (Triton kernels, CUDA graphs).
This module runs the same checkpoint with the repo's eager reference decoder
(scripts/s2_serve_controls.depth_generate) and the PRODUCTION sampling / stop
rules copied from maya3.engine.Engine._cb0 / _plan:
  - prompt: maya3.prompt NamedSpeakerBuilder ("{Charvi}: text"), 32 codebooks
  - codebook 0: temperature 0.9, top-k 64, presence penalty 0.8 over 12 frames
  - stop: controlled (argmax AEOS / p>=0.35 / hazard>=0.6, after min frames)
  - depth: temperature 0.7, top-k 64
  - cap: duration-prior guard (runaway protection)
  - long text: split into ~20 s pieces joined with 0.15 s gaps (engine default)
Same weights + same rules => same voice as the Azure service; only the GPU differs.

Mac-specific choices (measured on an M1 Pro, 16 GB):
  - backbone fp16: bf16 has no native support on M1 (700 ms/step vs 71 ms in fp16)
  - depth decoder fp16, as in the production engine (1.1 GB less memory)
  - many lines decoded together: the depth decoder is launch-bound, 8 rows cost
    ~1.1x one row, so lines are batched (continuous batching, BATCH rows).
"""
from __future__ import annotations

import collections
import gc
import gc
import os
import sys
import time
from pathlib import Path

import numpy as np
import torch

MAYA_SRC = Path(__file__).resolve().parents[1] / "maya2-native-src"
for p in (MAYA_SRC, MAYA_SRC / "scripts"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")

CKPT_REPO = "maya-research/maya2-native"
CKPT_REVISION = "87a83efdd6551e038246b6b37836a6264713eec3"   # same as the Azure image
SR = 24000
FRAME = 1920
Q = 32

# production defaults (maya3.engine.EngineConfig)
CB0_TEMP, CB0_TOP_K, CB0_REP, CB0_REP_WIN = 0.9, 64, 0.8, 12
DEPTH_TEMP, DEPTH_TOP_K = 0.7, 64
HARD_CAP, CHUNK_S, GAP_S = 1500, 20.0, 0.15
LANGS = {"hindi": "hi", "marathi": "mr", "english": "en", "hi": "hi", "mr": "mr", "en": "en"}
DT = torch.float16


class _Row:
    """One piece being decoded."""
    __slots__ = ("job", "k", "past", "h", "hist", "hazard", "frames", "cap", "minimum", "reason")


class MacMaya:
    def __init__(self, voice="Charvi", device=None, log=print):
        from maya3 import guards as G
        from maya3.hub import resolve
        from maya3.prompt import VoiceRegistry, load_named_voices, MODES
        from tts.data.packing_v2 import PackerV2
        from tts.model.load_s3 import load_model_for_eval
        from transformers import MimiModel
        import s2_serve_controls as S

        self.S, self.G, self.log = S, G, log
        self.dev = device or ("mps" if torch.backends.mps.is_available() else "cpu")
        t0 = time.time()
        r = resolve(CKPT_REPO, revision=CKPT_REVISION)
        mcfg = {"model": {"backbone": r["backbone_dir"], "attn": "sdpa"}, "data": {"max_tokens": 8192}}
        self.model, _ = load_model_for_eval(r["ckpt"], device=self.dev, dtype=DT, cfg=mcfg,
                                            config=str(MAYA_SRC / "configs/s3_fresh_v1.yaml"),
                                            amortize_frac=1.0, require_anchor=True, verbose=False)
        self.model.depth.float()          # speaker memory is computed in fp32, then the depth stack goes fp16
        self.model.eval()
        self.packer = PackerV2(self.model.backbone.tokenizer, self.model.backbone.token_ids, max_tokens=8192)
        self.prior = S.load_prior(str(MAYA_SRC / "configs/text_frames_prior.json"))
        self.dur = G.DurationPrior()
        self.gcfg = G.GuardConfig()
        self.mimi = MimiModel.from_pretrained(r["mimi_dir"]).to(self.dev).eval()

        reg = VoiceRegistry()
        load_named_voices(reg, r["voices_json"])
        self.voices = sorted(reg.ids())
        self.voice = v = reg.get(voice)              # raises if unknown
        use_icl, use_mem = MODES[v.mode]
        v.prefix = v.builder.prefix(self.packer, v)
        v.spk_refs = (np.asarray(v.ecapa, np.float32).reshape(1, 192) if v.ecapa is not None
                      else np.zeros((1, 192), np.float32))
        with torch.inference_mode():
            refs = torch.as_tensor(v.spk_refs, device=self.dev)[None]
            v.mem = self.model.depth.spk_memory(refs, "ecapa", null_mask=torch.tensor([not use_mem], device=self.dev))
        # depth decoder in fp16 like the production engine (EngineConfig.depth_dtype="fp16"): same speed
        # on MPS as fp32 and 1.1 GB less memory (matters on a 16 GB Mac)
        self.model.depth.half()
        v.mem = v.mem.half()
        v.rmask = torch.ones(1, 1, dtype=torch.bool, device=self.dev)
        self.load_s = time.time() - t0
        log(f"[maya] loaded on {self.dev} in {self.load_s:.0f}s, voice={v.id}")

    # -------------------------------------------------------------- helpers
    def split(self, text, language):
        lang = LANGS[language.lower()]
        return self.S.split_text(" ".join(text.split()), lang, self.prior, CHUNK_S)

    def expected_audio_s(self, text, language):
        lang = LANGS[language.lower()]
        return sum(self.S.expected_frames(self.prior, lang, len(p))[0] for p in self.split(text, language)) * FRAME / SR

    @torch.inference_mode()
    def _admit(self, job, k, seed):
        S, m, v = self.S, self.model, self.voice
        text, lang = job["pieces"][k], job["lang"]
        ex = v.builder.example(self.packer, v, text, lang)
        prompt, _ = S.prompt_from_example(ex, m, self.dev, DT, Q)
        ef, er = S.expected_frames(self.prior, lang, len(text))
        cap = min(HARD_CAP, int(2.0 * (ef + er) + 40))
        cap = min(cap, max(int(ef * 0.5) + 8, self.dur.cap_frames(text, lang, self.gcfg.dur_k, self.gcfg.dur_margin_s)))
        r = _Row()
        r.job, r.k = job, k
        h, r.past = m.backbone(prompt.to(DT), use_cache=True)
        r.h = h[:, -1]
        r.hist, r.hazard, r.frames, r.cap, r.minimum, r.reason = [], 0.0, 0, cap, max(4, int(0.5 * ef)), None
        job["codes"][k] = []
        return r

    def _decode_codes(self, frames):
        if not frames:
            return np.zeros(0, np.float32)
        codes = torch.stack(frames, -1)[None].long()          # [1, 32, F]
        with torch.inference_mode():
            wav = self.mimi.decode(codes).audio_values[0, 0].float().cpu().numpy()
        return np.clip(wav, -1, 1).astype(np.float32)

    # -------------------------------------------------------------- public
    @torch.inference_mode()
    def synth_many(self, items, batch=8, seed=20261024):
        """items: iterable of (key, text, language). Yields (key, wav float32 24 kHz, info) as each line finishes.
        Lines are decoded `batch` at a time (continuous batching)."""
        from tts.tokens import AEOS_CLASS
        S, m, v, dev = self.S, self.model, self.voice, self.dev
        torch.manual_seed(seed)
        rng = torch.Generator(device="cpu").manual_seed(seed)
        todo = collections.deque()
        for key, text, language in items:
            pieces = self.split(text, language)
            job = {"key": key, "lang": LANGS[language.lower()], "pieces": pieces, "codes": {}, "done": 0,
                   "reasons": {}, "t0": None}
            for k in range(len(pieces)):
                todo.append((job, k))
        rows = []
        while todo or rows:
            while todo and len(rows) < batch:
                job, k = todo.popleft()
                if job["t0"] is None:
                    job["t0"] = time.time()
                rows.append(self._admit(job, k, seed))
            # ---- codebook 0 + controlled stop (all rows at once, sampled on the CPU)
            H = torch.cat([r.h for r in rows], 0)
            logits = (m.backbone.cb0_logits(H).float() / CB0_TEMP).cpu()
            live = []
            for i, r in enumerate(rows):
                lg = logits[i]
                if r.hist:
                    lg[torch.tensor(r.hist[-CB0_REP_WIN:])] -= CB0_REP   # presence penalty (unique codes)
                kth = lg.topk(CB0_TOP_K).values[-1]
                lg = lg.masked_fill(lg < kth, -float("inf"))
                p = lg.softmax(-1)
                pa = float(p[AEOS_CLASS])
                if r.frames >= r.minimum:
                    r.hazard = 1 - (1 - r.hazard) * (1 - pa)
                    if int(p.argmax()) == AEOS_CLASS:
                        r.reason = "aeos_argmax"
                    elif pa >= 0.35:
                        r.reason = "aeos_tau"
                    elif r.hazard >= 0.6:
                        r.reason = "aeos_hazard"
                if r.reason is None and r.frames >= r.cap:
                    r.reason = "cap"
                if r.reason is not None:
                    continue
                q = p.clone()
                q[AEOS_CLASS] = 0
                cb0 = int(torch.multinomial(q / q.sum(), 1, generator=rng))
                r.hist.append(cb0)
                live.append((i, r, cb0))
            # ---- depth decoder: all live rows in one batch
            if live:
                hb = torch.cat([r.h for _, r, _ in live], 0).half()
                cb = torch.tensor([c for _, _, c in live], device=dev)
                n = len(live)
                frames = S.depth_generate(m.depth, hb, cb, v.mem.expand(n, -1, -1).contiguous(), Q, DEPTH_TEMP,
                                          DEPTH_TOP_K, 0.0, v.rmask.expand(n, -1).contiguous())
                fb = m.audio_in.frames(frames, Q).to(DT)
                for j, (_, r, _) in enumerate(live):
                    r.job["codes"][r.k].append(frames[j])
                    r.frames += 1
                    h, r.past = m.backbone(fb[j].reshape(1, 1, -1).contiguous(), past_key_values=r.past, use_cache=True)
                    r.h = h[:, -1]
            # ---- finished pieces / lines
            keep = []
            for r in rows:
                if r.reason is None:
                    keep.append(r)
                    continue
                job = r.job
                job["reasons"][r.k] = r.reason
                job["done"] += 1
                r.past = None
                if job["done"] == len(job["pieces"]):
                    parts = []
                    for k in range(len(job["pieces"])):
                        if k:
                            parts.append(np.zeros(int(GAP_S * SR), np.float32))
                        parts.append(self._decode_codes(job["codes"][k]))
                    wav = np.concatenate(parts)
                    yield job["key"], wav, {
                        "audio_s": round(len(wav) / SR, 2), "pieces": len(job["pieces"]),
                        "stops": [job["reasons"][k] for k in range(len(job["pieces"]))],
                        "wall_s": round(time.time() - job["t0"], 1)}
                    job["codes"] = None
                    # Without this the MPS allocator keeps a buffer for every KV-cache size it
                    # has seen (measured: 7.6 -> 9+ GB in 32 lines, ~23 GB over a long run).
                    # Costs no measurable speed.
                    gc.collect()
                    if dev == "mps":
                        torch.mps.empty_cache()
            rows = keep
