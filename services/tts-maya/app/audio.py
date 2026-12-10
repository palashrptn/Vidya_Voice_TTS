"""Audio encoding. MP3 settings are identical for files and streams (no ID3
tag, no Xing header, 64 kbps CBR mono) so cached clips and live streams can be
concatenated back to back into one continuous MP3 stream for the app."""

import io
import os
import subprocess
import threading

import soundfile as sf

MP3_BITRATE = os.environ.get("MP3_BITRATE", "64k")
_MP3_OUT = ["-codec:a", "libmp3lame", "-b:a", MP3_BITRATE, "-ac", "1",
            "-id3v2_version", "0", "-write_xing", "0", "-f", "mp3"]


def to_wav_bytes(audio, sample_rate: int) -> bytes:
    buf = io.BytesIO()
    sf.write(buf, audio, sample_rate, format="WAV")
    return buf.getvalue()


def wav_to_mp3(wav_bytes: bytes) -> bytes:
    proc = subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-f", "wav", "-i", "pipe:0", *_MP3_OUT, "pipe:1"],
        input=wav_bytes, capture_output=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed: {proc.stderr.decode()[:300]}")
    return proc.stdout


class Mp3Stream:
    """Encode a PCM s16le 24 kHz chunk iterator to MP3 while it is still being
    generated. Iterate the instance to get MP3 bytes as soon as ffmpeg emits
    them. `stats` is filled in as the stream runs; call close() always."""

    def __init__(self, pcm_iter, sample_rate: int = 24000):
        self.stats = {"samples": 0, "error": None}
        self._pcm_iter = pcm_iter
        # Low-latency flags: by default ffmpeg reads ahead ~1.2 s of input to
        # analyze the stream before encoding (measured). The input format is
        # fully specified, so skip analysis and pass packets straight through.
        self._proc = subprocess.Popen(
            ["ffmpeg", "-loglevel", "error",
             "-probesize", "32", "-analyzeduration", "0",
             "-fflags", "+nobuffer", "-flags", "low_delay",
             "-f", "s16le", "-ar", str(sample_rate), "-ac", "1", "-i", "pipe:0",
             "-flush_packets", "1", *_MP3_OUT, "pipe:1"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            bufsize=0,
        )
        self._writer = threading.Thread(target=self._feed, daemon=True)
        self._writer.start()

    def _feed(self):
        try:
            for pcm in self._pcm_iter:
                self.stats["samples"] += len(pcm) // 2
                self._proc.stdin.write(pcm)
        except BrokenPipeError:
            pass  # reader closed early (client went away)
        except Exception as e:  # noqa: BLE001
            self.stats["error"] = f"{type(e).__name__}: {e}"
        finally:
            try:
                self._proc.stdin.close()
            except Exception:  # noqa: BLE001
                pass
            close = getattr(self._pcm_iter, "close", None)
            if close:
                try:
                    close()  # releases the engine seat if we stopped early
                except Exception:  # noqa: BLE001
                    pass

    def __iter__(self):
        fd = self._proc.stdout.fileno()
        while True:
            data = os.read(fd, 65536)
            if not data:
                break
            yield data
        self._writer.join(timeout=5)

    def close(self):
        """Non-blocking (safe to call from the event loop): kill the encoder;
        the feeder thread then hits a broken pipe, closes the engine stream
        (freeing its GPU seat) and exits on its own."""
        if self._proc.poll() is None:
            self._proc.kill()
            # reap it off the event loop so no <defunct> process lingers
            threading.Thread(target=self._proc.wait, daemon=True).start()
