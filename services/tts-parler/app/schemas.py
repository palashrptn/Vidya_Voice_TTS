"""Request/response schemas for the Vidya TTS service."""

from pydantic import BaseModel


class TTSRequest(BaseModel):
    text: str
    language: str = "hindi"               # hindi | marathi | english
    format: str = "mp3"                   # mp3 (default) | wav
    voice_description: str | None = None  # testing override only
