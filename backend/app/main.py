from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

import app.packs.banking
import app.packs.helpdesk
from app.api.analytics import router as analytics_router
from app.api.control_plane import router as control_plane_router
from app.api.sessions import router as sessions_router
from app.config import Settings, get_settings
from app.core.packs import PACK_REGISTRY
from app.observability import (
    configure_logging,
    register_observability_middleware,
    setup_observability,
    teardown_observability,
)
from app.voice.ws import router as voice_ws_router

settings = get_settings()
configure_logging(settings)


def validate_production_secrets(cfg: Settings) -> None:
    if cfg.app_env.lower() != "production":
        return
    for name, val in (
        ("SESSION_SECRET", cfg.session_secret),
        ("CONFIRMATION_HMAC_SECRET", cfg.confirmation_hmac_secret),
    ):
        if not val or val.startswith("change-me") or len(val) < 32:
            raise RuntimeError(
                f"{name} must be a strong non-default secret (>= 32 chars) in production"
            )


@asynccontextmanager
async def lifespan(app_instance: FastAPI):
    cfg = get_settings()
    validate_production_secrets(cfg)
    setup_observability(app_instance, cfg)
    log = structlog.get_logger("startup")
    log.info(
        "providers_configured",
        app_env=cfg.app_env,
        stt=cfg.stt_provider,
        tts=cfg.tts_provider,
        sms=cfg.sms_provider,
        livekit_configured=bool(cfg.livekit_url and cfg.livekit_api_key and cfg.livekit_api_secret),
        llm=cfg.llm_provider,
        embeddings=cfg.embedding_provider,
        vad=cfg.vad_provider,
        redis_configured=bool(cfg.redis_url),
        any_fake="fake"
        in (
            cfg.stt_provider.lower(),
            cfg.tts_provider.lower(),
            cfg.llm_provider.lower(),
            cfg.embedding_provider.lower(),
        ),
    )
    yield
    teardown_observability(app_instance)


app = FastAPI(title="Voice Agent API", version="0.1.0", lifespan=lifespan)
register_observability_middleware(app)

origins = [o.strip() for o in settings.cors_origins.split(",") if o.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(sessions_router)
app.include_router(analytics_router)
app.include_router(control_plane_router)
app.include_router(voice_ws_router)


@app.get("/api/v1/packs")
async def list_packs() -> dict[str, object]:
    return {"packs": PACK_REGISTRY.list_packs()}


@app.get("/health")
async def health() -> dict[str, object]:
    return {
        "status": "ok",
        "env": settings.app_env,
        "providers": {
            "stt": settings.stt_provider,
            "tts": settings.tts_provider,
            "sms": settings.sms_provider,
            "livekit": "configured"
            if (settings.livekit_url and settings.livekit_api_key and settings.livekit_api_secret)
            else "unconfigured",
            "llm": settings.llm_provider,
            "db": "postgres",
        },
    }
