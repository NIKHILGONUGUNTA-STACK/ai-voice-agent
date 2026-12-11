from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: str = "development"
    cors_origins: str = "http://localhost:5173"

    database_url: str = "postgresql+asyncpg://voice_agent:voice_agent@localhost:5432/voice_agent"
    database_url_sync: str = "postgresql://voice_agent:voice_agent@localhost:5432/voice_agent"
    session_secret: str = "change-me-in-dev-only-session-secret"
    confirmation_hmac_secret: str = "change-me-in-dev-only-hmac-secret"
    ws_token_ttl_s: int = 300

    llm_provider: str = "fake"
    llm_api_key: str = ""
    llm_model: str = "gemini-3.5-flash-lite"
    llm_fallback_models: str = "gemini-3.5-flash,gemini-2.5-flash"
    llm_timeout_s: float = 8.0

    stt_provider: str = "fake"
    stt_api_key: str = ""
    stt_api_url: str = ""
    stt_timeout_s: float = 5.0

    tts_provider: str = "fake"
    tts_api_key: str = ""
    tts_api_url: str = ""
    tts_voice: str = "en-IN-Standard-A"
    tts_timeout_s: float = 5.0

    embedding_provider: str = "fake"
    embedding_api_key: str = ""
    embedding_model: str = "gemini-embedding-001"
    embedding_dim: int = 768

    tool_timeout_s: float = 3.0

    audio_sample_rate: int = 16000
    audio_frame_ms: int = 20
    endpoint_silence_ms: int = 600
    vad_min_speech_ms: int = 200
    vad_energy_threshold: float = 300.0
    barge_in_min_ms: int = 150

    confirmation_ttl_s: int = 120
    auth_idle_timeout_s: int = 600
    max_auth_attempts: int = 3
    kb_min_similarity: float = 0.35
    asr_min_confidence: float = 0.55

    rates_path: Path = Path("../data/kb/rates.json")
    kb_data_dir: Path = Path("../data/kb")
    log_level: str = "INFO"


@lru_cache
def get_settings() -> Settings:
    return Settings()
