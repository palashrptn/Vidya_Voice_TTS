# Maya2-native T4 benchmark image.
# Weights are DOWNLOADED AT FIRST STARTUP from Hugging Face (~6-8 GB:
# maya2-native + kyutai/mimi + speechbrain ECAPA) into the container's disk —
# keeps this image small for a one-off benchmark. First boot: several minutes.
FROM python:3.12-bookworm

# ffmpeg: mp3 out. git: editable install. gcc is present in bookworm (Triton
# JIT needs a C compiler at runtime).
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg git \
    && rm -rf /var/lib/apt/lists/*

# maya3 pins torch 2.8.0 cu128 (wheels bundle CUDA libs; host needs a
# CUDA 12.8-capable NVIDIA driver). Editable install keeps Triton's kernel
# cache inside the repo dir, per their docs.
RUN git clone --depth 1 https://github.com/MayaResearch/maya2-native /opt/maya3
RUN pip install --no-cache-dir -e "/opt/maya3[server]" \
      --extra-index-url https://download.pytorch.org/whl/cu128 \
    && pip install --no-cache-dir fastapi "uvicorn[standard]" soundfile

COPY server.py /srv/server.py
WORKDIR /srv

ENV VOICE=Jahnavi
ENV MAX_SEATS=4
# Every runtime-written path must be writable by ANY user: Azure Container
# Apps may not run the container with root's write access to /. Pre-create
# the dirs world-writable, and keep caches under them (HF weights ~7 GB,
# Triton JIT kernels).
ENV HF_HOME=/cache/hf
ENV TRITON_CACHE_DIR=/cache/triton
ENV XDG_CACHE_HOME=/cache/xdg
ENV TORCHINDUCTOR_CACHE_DIR=/cache/inductor
RUN mkdir -p /cache/hf /cache/triton /cache/xdg /cache/inductor \
    && chmod -R 0777 /cache /opt/maya3

EXPOSE 8000
CMD ["uvicorn", "server:app", "--host", "0.0.0.0", "--port", "8000"]
