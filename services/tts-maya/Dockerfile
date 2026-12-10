# Vidya TTS — Maya2-native production inference service (Azure T4).
FROM python:3.12-bookworm

# ffmpeg: MP3 encoding (files + live streams). git: engine install.
# gcc (in bookworm): Triton JIT-compiles kernels at runtime.
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg git \
    && rm -rf /var/lib/apt/lists/*

# Engine code pinned to a known commit (reproducible builds).
ARG MAYA_CODE_COMMIT=c6b376868e268551d065c4206193e96257bef4a1
RUN git clone https://github.com/MayaResearch/maya2-native /opt/maya3 \
    && git -C /opt/maya3 checkout ${MAYA_CODE_COMMIT}
RUN pip install --no-cache-dir -e "/opt/maya3[server]" \
      --extra-index-url https://download.pytorch.org/whl/cu128 \
    && pip install --no-cache-dir fastapi "uvicorn[standard]" soundfile

# All runtime-written paths world-writable: Azure Container Apps may run the
# container without root write access to / (this broke the first benchmark).
ENV HF_HOME=/cache/hf \
    TRITON_CACHE_DIR=/cache/triton \
    XDG_CACHE_HOME=/cache/xdg \
    TORCHINDUCTOR_CACHE_DIR=/cache/inductor
RUN mkdir -p /cache/hf /cache/triton /cache/xdg /cache/inductor

# Bake the weights (~7 GB: maya2-native + kyutai/mimi + speechbrain ECAPA)
# using the engine's own resolver, so exactly the files it loads are cached.
# The model revision is pinned to the one benchmarked on the T4.
ARG MAYA_MODEL_REVISION=87a83efdd6551e038246b6b37836a6264713eec3
RUN python -c "from maya3.hub import resolve; import json; \
print(json.dumps(resolve('maya-research/maya2-native', revision='${MAYA_MODEL_REVISION}'), indent=1))" \
    && chmod -R 0777 /cache /opt/maya3

# From here on: never touch the network. The engine reads the baked cache.
ENV HF_HUB_OFFLINE=1 \
    TRANSFORMERS_OFFLINE=1 \
    VOICE=Charvi \
    MAX_SEATS=4 \
    MODEL_VERSION=maya2-native-1.0

COPY app/ /srv/app/
WORKDIR /srv

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
