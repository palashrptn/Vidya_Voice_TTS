"""Audio encoding: numpy -> WAV bytes -> MP3 (ffmpeg)."""

import io
import os
import subprocess

import soundfile as sf

MP3_BITRATE = os.environ.get("MP3_BITRATE", "64k")


def to_wav_bytes(audio, sample_rate: int) -> bytes:
    buf = io.BytesIO()
    sf.write(buf, audio, sample_rate, format="WAV")
    return buf.getvalue()


def wav_to_mp3(wav_bytes: bytes) -> bytes:
    proc = subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-f", "wav", "-i", "pipe:0",
         "-codec:a", "libmp3lame", "-b:a", MP3_BITRATE, "-ac", "1", "-f", "mp3", "pipe:1"],
        input=wav_bytes, capture_output=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed: {proc.stderr.decode()[:300]}")
    return proc.stdout
