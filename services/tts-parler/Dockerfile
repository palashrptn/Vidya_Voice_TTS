# Vidya TTS — Indic Parler-TTS inference service (FastAPI, batch size 1)
FROM pytorch/pytorch:2.4.0-cuda12.1-cudnn9-runtime

WORKDIR /srv

# git: parler-tts installs from GitHub. ffmpeg: WAV -> MP3.
RUN apt-get update && apt-get install -y --no-install-recommends git ffmpeg \
    && rm -rf /var/lib/apt/lists/*

# parler-tts pins an older protobuf; the tokenizer needs >=5.27 — install
# parler first, then force-upgrade protobuf past the resolver (works at runtime).
COPY requirements.txt /srv/requirements.txt
RUN pip install --no-cache-dir \
      "git+https://github.com/huggingface/parler-tts.git" \
      fastapi "uvicorn[standard]" soundfile \
    && pip install --no-cache-dir --upgrade "protobuf>=5.27" sentencepiece

# Bake the model into the image -> fully offline in production.
COPY models/indic-parler-tts/ /models/indic-parler-tts/
# From flan-t5-large only the description TOKENIZER is used (the T5 text
# encoder itself ships inside indic-parler-tts) — skip its ~12 GB of weights.
COPY models/flan-t5-large/config.json \
     models/flan-t5-large/tokenizer.json \
     models/flan-t5-large/tokenizer_config.json \
     models/flan-t5-large/special_tokens_map.json \
     models/flan-t5-large/spiece.model \
     /models/flan-t5-large/

COPY app/ /srv/app/

# Never contact Hugging Face at runtime
ENV HF_HUB_OFFLINE=1
ENV TRANSFORMERS_OFFLINE=1
ENV MODEL_DIR=/models/indic-parler-tts
ENV DESC_TOKENIZER_DIR=/models/flan-t5-large

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]