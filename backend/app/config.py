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

    database_url: str = "postgresql+asyncpg://voice_agent:voice_agent@localhost:5434/voice_agent"
    database_url_sync: str = "postgresql://voice_agent:voice_agent@localhost:5434/voice_agent"
    redis_url: str = ""
    rate_limit_per_min: int = 120
    session_secret: str = "change-me-in-dev-only-session-secret"
    confirmation_hmac_secret: str = "change-me-in-dev-only-hmac-secret"
    ws_token_ttl_s: int = 300

    llm_provider: str = "gemini"
    llm_api_key: str = ""
    llm_model: str = "gemini-3.5-flash-lite"
    llm_fallback_models: str = "gemini-3.5-flash,gemini-2.5-flash"
    llm_timeout_s: float = 8.0

    stt_provider: str = "gemini"
    stt_api_key: str = ""
    stt_api_url: str = ""
    stt_model: str = "gemini-3.5-flash-lite"
    stt_timeout_s: float = 5.0

    tts_provider: str = "edge"
    tts_api_key: str = ""
    tts_api_url: str = ""
    tts_voice: str = "en-IN-NeerjaNeural"
    tts_voice_hi: str = "hi-IN-SwaraNeural"
    tts_voice_te: str = "te-IN-ShrutiNeural"
    tts_voice_ta: str = "ta-IN-PallaviNeural"
    tts_timeout_s: float = 5.0
    azure_speech_region: str = "centralindia"
    sarvam_tts_speaker: str = "anushka"

    vad_provider: str = "silero"
    vad_speech_threshold: float = 0.5

    embedding_provider: str = "gemini"
    embedding_api_key: str = ""
    embedding_model: str = "gemini-embedding-001"
    embedding_dim: int = 768

    tool_timeout_s: float = 3.0

    sms_provider: str = "fake"
    sms_api_key: str = ""
    sms_account_sid: str = ""
    sms_sender_id: str = ""
    sms_dlt_template_id: str = ""
    sms_timeout_s: float = 5.0

    livekit_url: str = ""
    livekit_api_key: str = ""
    livekit_api_secret: str = ""

    otel_enabled: bool = False
    otel_service_name: str = "voice-agent-platform"
    otel_exporter_otlp_endpoint: str = ""
    otel_exporter_otlp_headers: str = ""
    otel_traces_exporter: str = "otlp"
    otel_metrics_exporter: str = "otlp"
    otel_metrics_export_interval: int = 15000
    otel_environment: str = "development"
    otel_sample_ratio: float = 1.0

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
    config_dir: Path = Path("../config")
    prompts_dir: Path = Path("../prompts")
    prompt_version: str = "v1"
    log_level: str = "INFO"


@lru_cache
def get_settings() -> Settings:
    return Settings()
