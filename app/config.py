"""Application configuration loaded from environment variables."""

from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime settings for VoiceBook."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "VoiceBook"
    app_env: str = "development"
    log_level: str = "INFO"
    host: str = "0.0.0.0"
    port: int = 8000

    # Database
    database_url: str = "sqlite+aiosqlite:///./voicebook.db"

    # LLM (LiteLLM)
    llm_model: str = "gemini/gemini-2.5-flash"
    llm_secondary_model: str = "openai/gpt-4o-mini"
    llm_temperature: float = 0.2
    llm_max_tokens: int = 512
    gemini_api_key: str | None = None
    openai_api_key: str | None = None
    anthropic_api_key: str | None = None
    openrouter_api_key: str | None = None

    # STT
    stt_provider: Literal["faster_whisper", "deepgram"] = "faster_whisper"
    whisper_model_size: str = "base.en"
    whisper_compute_type: str = "int8"
    deepgram_api_key: str | None = None
    deepgram_language: str = "en-IN"

    # TTS
    tts_provider: Literal["edge_tts", "piper"] = "edge_tts"
    edge_tts_voice: str = "en-US-JennyNeural"
    piper_model_path: str | None = None

    # VAD
    vad_threshold: float = 0.5
    vad_min_silence_ms: int = 500
    vad_speech_pad_ms: int = 150

    # Observability (Langfuse)
    langfuse_public_key: str | None = None
    langfuse_secret_key: str | None = None
    langfuse_host: str = "https://cloud.langfuse.com"

    # Business defaults (India / IST)
    clinic_name: str = "CarePlus Clinic"
    clinic_location: str = "Kollam, Kerala"
    timezone_name: str = "Asia/Kolkata"
    timezone_label: str = "IST"

    @property
    def sync_database_url(self) -> str:
        """Return a synchronous SQLAlchemy URL for Alembic or sync helpers."""
        url = self.database_url
        if url.startswith("sqlite+aiosqlite://"):
            return url.replace("sqlite+aiosqlite://", "sqlite://", 1)
        if url.startswith("postgresql+asyncpg://"):
            return url.replace("postgresql+asyncpg://", "postgresql+psycopg2://", 1)
        return url

    @property
    def async_database_url(self) -> str:
        """Ensure async driver prefix for Postgres URLs from Render/Neon/Supabase."""
        url = self.database_url
        if url.startswith("postgres://"):
            return url.replace("postgres://", "postgresql+asyncpg://", 1)
        if url.startswith("postgresql://") and "+asyncpg" not in url:
            return url.replace("postgresql://", "postgresql+asyncpg://", 1)
        return url


@lru_cache
def get_settings() -> Settings:
    """Return cached settings instance."""
    return Settings()
