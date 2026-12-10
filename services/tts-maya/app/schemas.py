"""Request schema for the Vidya TTS service."""

from pydantic import BaseModel


class TTSRequest(BaseModel):
    text: str
    language: str = "hindi"            # hindi | marathi | english (or hi | mr | en)
    format: str = "mp3"                # mp3 (default) | wav   (/v1/tts only)
    voice: str | None = None           # built-in Maya voice; default from VOICE env
    voice_description: str | None = None  # Parler-era field: accepted and ignored
