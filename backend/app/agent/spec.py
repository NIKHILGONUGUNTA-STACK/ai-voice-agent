"""Declarative AgentSpec schema and validation (Phase P1-B B2)."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from app.core.packs import PACK_REGISTRY


class PackRef(BaseModel):
    id: str = "banking"
    version: str = "0.1.0"


class PromptRef(BaseModel):
    template_id: str = "default"
    version: str = "1"
    system_instructions: str = ""
    disclosure: str = ""


class ModelRef(BaseModel):
    provider: str = "gemini"
    model: str = "gemini-3.5-flash-lite"


class VoiceRef(BaseModel):
    stt_provider: str = "gemini"
    tts_provider: str = "edge"
    language: str = "auto"


class KBRef(BaseModel):
    id: str = "default"


class AgentSpec(BaseModel):
    schema_version: int = 1
    pack: PackRef = Field(default_factory=PackRef)
    prompt: PromptRef = Field(default_factory=PromptRef)
    model: ModelRef = Field(default_factory=ModelRef)
    voice: VoiceRef = Field(default_factory=VoiceRef)
    tools: list[str] = Field(default_factory=list)
    knowledge_base: KBRef = Field(default_factory=KBRef)


_FORBIDDEN_SECRET_KEYS = ("api_key", "secret", "token", "password", "auth_token")


def _check_no_inline_secrets(obj: Any, path: str = "") -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            kl = str(k).lower()
            if any(bad in kl for bad in _FORBIDDEN_SECRET_KEYS):
                raise ValueError(f"Inline secret field {path}{k!r} is forbidden in AgentSpec.")
            _check_no_inline_secrets(v, f"{path}{k}.")
    elif isinstance(obj, list):
        for item in obj:
            _check_no_inline_secrets(item, path)


def validate_agent_spec(raw: dict[str, Any]) -> AgentSpec:
    """Validate AgentSpec schema, forbid inline secrets, and check pack + tools."""
    _check_no_inline_secrets(raw)
    spec = AgentSpec.model_validate(raw)

    try:
        pack = PACK_REGISTRY.get(spec.pack.id)
    except KeyError as exc:
        raise ValueError(f"Unsupported pack: {spec.pack.id!r}") from exc

    allowed_tools = set(pack.tools)
    invalid_tools = [t for t in spec.tools if t not in allowed_tools]
    if invalid_tools:
        raise ValueError(f"Unsupported tools for pack {spec.pack.id!r}: {invalid_tools}")

    if spec.model.provider.lower() not in ("gemini", "fake"):
        raise ValueError(f"Unsupported model provider: {spec.model.provider!r}")
    if spec.voice.stt_provider.lower() not in ("gemini", "sarvam", "http", "fake"):
        raise ValueError(f"Unsupported STT provider: {spec.voice.stt_provider!r}")
    if spec.voice.tts_provider.lower() not in ("edge", "azure", "sarvam", "http", "fake"):
        raise ValueError(f"Unsupported TTS provider: {spec.voice.tts_provider!r}")
    return spec
