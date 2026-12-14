"""Semantic span/log attribute constants and recursive PII/secret redaction."""

from __future__ import annotations

import re
from typing import Any

TENANT_ID = "tenant.id"
ORGANIZATION_ID = "organization.id"
WORKSPACE_ID = "workspace.id"
SESSION_ID = "session.id"
AGENT_ID = "agent.id"
AGENT_VERSION_ID = "agent.version.id"
REQUEST_ID = "request.id"
PRINCIPAL_TYPE = "principal.type"

LLM_PROVIDER = "llm.provider"
LLM_MODEL = "llm.model"
LLM_OPERATION = "llm.operation"
LLM_INPUT_TOKENS = "llm.usage.input_tokens"
LLM_OUTPUT_TOKENS = "llm.usage.output_tokens"
LLM_FINISH_REASON = "llm.finish_reason"
LLM_RETRIES = "llm.retries"

STT_PROVIDER = "stt.provider"
STT_MODEL = "stt.model"
STT_AUDIO_BYTES = "stt.audio_bytes"
STT_CONFIDENCE = "stt.confidence"

TTS_PROVIDER = "tts.provider"
TTS_VOICE = "tts.voice"
TTS_STREAMING = "tts.streaming"
TTS_FORMAT = "tts.format"
TTS_FIRST_BYTE_MS = "tts.first_byte_ms"

TOOL_NAME = "tool.name"
TOOL_CONNECTOR = "tool.connector"
TOOL_IDEMPOTENCY = "tool.idempotency"
POLICY_DECISION = "policy.decision"
POLICY_CONFIRM_REQUIRED = "policy.confirmation_required"
POLICY_CONFIRM_SUPPLIED = "policy.confirmation_supplied"
POLICY_PERMITTED = "policy.permitted"
POLICY_REJECTION_CATEGORY = "policy.rejection_category"

ORCHESTRATOR_MODEL_CALLS = "orchestrator.model_calls"
ORCHESTRATOR_TOOL_CALLS = "orchestrator.tool_calls"
ORCHESTRATOR_OUTCOME = "orchestrator.outcome"

ERROR_CATEGORY = "error.category"

_SENSITIVE_KEY_PARTS = (
    "authorization",
    "api_key",
    "apikey",
    "secret",
    "token",
    "password",
    "passcode",
    "otp",
    "pin",
    "cvv",
    "x-api-key",
    "transcript",
    "audio",
)


def redact_sensitive_dict(data: Any) -> Any:
    """Recursively redact sensitive keys so credentials and raw transcripts never leak."""
    if isinstance(data, dict):
        out: dict[str, Any] = {}
        for k, v in data.items():
            kl = str(k).lower()
            if any(part in kl for part in _SENSITIVE_KEY_PARTS):
                out[k] = "[REDACTED]"
            else:
                out[k] = redact_sensitive_dict(v)
        return out
    if isinstance(data, list):
        return [redact_sensitive_dict(item) for item in data]
    if isinstance(data, tuple):
        return tuple(redact_sensitive_dict(item) for item in data)
    if isinstance(data, str):
        return re.sub(r"(?i)(bearer\s+)[A-Za-z0-9._\-]+", r"\1[REDACTED]", data)
    return data


def sanitize_error_category(exc: BaseException) -> str:
    """Return a safe, low-cardinality error category without leaking secrets or PII."""
    name = type(exc).__name__
    msg = str(exc).lower()
    if "timeout" in name.lower() or "timeout" in msg:
        return "timeout"
    if "429" in msg or "resource_exhausted" in msg or re.search(r"\brate[ _-]?limit", msg):
        return "rate_limit"
    if "401" in msg or "403" in msg or "unauthorized" in msg:
        return "auth_error"
    if "connect" in msg or "dns" in msg or "network" in msg:
        return "network_error"
    return name
