"""Application runtime wiring: WS tokens, ephemeral OTP store, and Orchestrator factory."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.llm import FakeLLMProvider, GeminiLLMProvider, LLMProvider
from app.agent.orchestrator import Orchestrator
from app.config import Settings
from app.db.models import Session as DbSession
from app.kb.providers import EmbeddingProvider, FakeEmbeddingProvider, GeminiEmbeddingProvider
from app.kb.rates import RatesLookup
from app.kb.retriever import KBRetriever
from app.mcp_servers.handoff_mcp import create_handoff_record
from app.policy.gateway import PolicyGateway


@dataclass
class PendingOTP:
    otp_hash: str
    customer_id: str
    attempts: int
    expires_at: datetime


class EphemeralOTPStore:
    """In-memory OTP store so OTPs never enter logs, LLM context, or database."""

    def __init__(self) -> None:
        self._store: dict[uuid.UUID, PendingOTP] = {}

    def issue(self, session_id: uuid.UUID, customer_id: str, ttl_s: int) -> str:
        otp = f"{secrets.randbelow(900000) + 100000}"
        self._store[session_id] = PendingOTP(
            otp_hash=hashlib.sha256(otp.encode("utf-8")).hexdigest(),
            customer_id=customer_id,
            attempts=0,
            expires_at=datetime.now(UTC) + timedelta(seconds=ttl_s),
        )
        return otp

    def verify(
        self, session_id: uuid.UUID, otp: str, max_attempts: int
    ) -> tuple[bool, str | None, bool]:
        """Return (ok, customer_id, locked)."""
        entry = self._store.get(session_id)
        if entry is None:
            return False, None, False
        if datetime.now(UTC) > entry.expires_at:
            self._store.pop(session_id, None)
            return False, None, False

        entry.attempts += 1
        candidate_hash = hashlib.sha256(otp.strip().encode("utf-8")).hexdigest()
        if hmac.compare_digest(candidate_hash, entry.otp_hash):
            self._store.pop(session_id, None)
            return True, entry.customer_id, False

        if entry.attempts >= max_attempts:
            self._store.pop(session_id, None)
            return False, None, True
        return False, None, False


otp_store = EphemeralOTPStore()


def issue_ws_token(session_id: uuid.UUID, secret: str, ttl_s: int) -> str:
    exp = int((datetime.now(UTC) + timedelta(seconds=ttl_s)).timestamp())
    msg = f"{session_id}|{exp}".encode()
    mac = hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()
    return f"{exp}.{mac}"


def verify_ws_token(session_id: uuid.UUID, token: str, secret: str) -> bool:
    if not token or "." not in token:
        return False
    exp_str, mac = token.split(".", 1)
    try:
        exp = int(exp_str)
    except ValueError:
        return False
    if datetime.now(UTC).timestamp() > exp:
        return False
    expected = hmac.new(
        secret.encode("utf-8"), f"{session_id}|{exp}".encode(), hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(mac, expected)


def build_llm_provider(settings: Settings) -> LLMProvider:
    provider = settings.llm_provider.lower().strip()
    if provider == "gemini":
        fallbacks = [m.strip() for m in settings.llm_fallback_models.split(",") if m.strip()]
        return GeminiLLMProvider(
            api_key=settings.llm_api_key,
            model=settings.llm_model,
            fallback_models=fallbacks,
            timeout_s=settings.llm_timeout_s,
        )
    if provider == "fake":
        return FakeLLMProvider()
    raise ValueError(f"Unsupported LLM_PROVIDER: {settings.llm_provider!r}")


def build_embedding_provider(settings: Settings) -> EmbeddingProvider:
    provider = settings.embedding_provider.lower().strip()
    if provider == "gemini":
        return GeminiEmbeddingProvider(
            api_key=settings.embedding_api_key or settings.llm_api_key,
            model=settings.embedding_model,
            dim=settings.embedding_dim,
        )
    if provider == "fake":
        return FakeEmbeddingProvider(dim=settings.embedding_dim)
    raise ValueError(f"Unsupported EMBEDDING_PROVIDER: {settings.embedding_provider!r}")


def build_orchestrator(
    db: AsyncSession,
    settings: Settings,
    *,
    llm: LLMProvider | None = None,
    embedder: EmbeddingProvider | None = None,
) -> Orchestrator:
    emb = embedder or build_embedding_provider(settings)
    retriever = KBRetriever(db, emb, min_similarity=settings.kb_min_similarity)
    rates = RatesLookup(settings.rates_path)

    async def public_handler(tool: str, args: dict[str, Any], lang: str) -> Any:
        if tool == "search_banking_knowledge":
            return await retriever.search(args["query"], product_type=args.get("product_type"))
        if tool == "get_rate":
            return rates.get_rate(args["product"], args.get("tenor"))
        return {}

    async def escalation_handler(sess: DbSession, args: dict[str, Any]) -> Any:
        return await create_handoff_record(
            db,
            session_id=sess.session_id,
            reason=str(args.get("reason", "Caller requested transfer")),
            summary=f"Session {sess.session_id} transferred in language {sess.language} (auth={sess.auth_state}).",
            auth_state=sess.auth_state,
            department_hint=args.get("department_hint"),
        )

    gateway = PolicyGateway(
        db,
        hmac_secret=settings.confirmation_hmac_secret,
        confirmation_ttl_s=settings.confirmation_ttl_s,
        public_handler=public_handler,
        escalation_handler=escalation_handler,
    )
    return Orchestrator(db, gateway, llm or build_llm_provider(settings))
