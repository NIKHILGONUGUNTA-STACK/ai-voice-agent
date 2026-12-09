from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = "postgresql+asyncpg://voice_agent:voice_agent@localhost:5432/voice_agent"
    database_url_sync: str = "postgresql://voice_agent:voice_agent@localhost:5432/voice_agent"
    session_secret: str = "change-me-in-dev-only-session-secret"
    confirmation_hmac_secret: str = "change-me-in-dev-only-hmac-secret"

    llm_provider: str = "fake"
    llm_api_key: str = ""
    llm_model: str = "gemini-2.5-flash"

    stt_provider: str = "fake"
    stt_api_key: str = ""

    tts_provider: str = "fake"
    tts_api_key: str = ""
    tts_voice: str = "en-IN-Standard-A"

    embedding_provider: str = "fake"
    embedding_api_key: str = ""

    endpoint_silence_ms: int = 600
    confirmation_ttl_s: int = 120
    auth_idle_timeout_s: int = 600
    max_auth_attempts: int = 3
    kb_min_similarity: float = 0.35
    asr_min_confidence: float = 0.55
    log_level: str = "INFO"


@lru_cache
def get_settings() -> Settings:
    return Settings()
