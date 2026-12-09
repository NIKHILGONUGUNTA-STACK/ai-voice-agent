"""Single-use HMAC-SHA256 confirmation tokens bound to exact tool + args."""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Confirmation


class ConfirmationError(Exception):
    """Raised when a confirmation token is invalid, expired, used, or mismatched."""


def canonical_args_hash(args: dict[str, Any]) -> str:
    payload = json.dumps(args, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _token_hmac(
    *,
    secret: str,
    session_id: uuid.UUID,
    tool: str,
    args_hash: str,
    card_ref: str,
    expires_at: datetime,
    nonce: str,
) -> str:
    msg = (
        f"{session_id}|{tool}|{args_hash}|{card_ref}|"
        f"{int(expires_at.timestamp())}|{nonce}"
    ).encode()
    return hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()


def _hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


async def issue_confirmation(
    db: AsyncSession,
    *,
    secret: str,
    session_id: uuid.UUID,
    tool: str,
    args: dict[str, Any],
    ttl_seconds: int = 120,
    idem_key: str | None = None,
) -> tuple[str, Confirmation]:
    now = datetime.now(UTC)
    expires_at = now + timedelta(seconds=ttl_seconds)
    args_hash = canonical_args_hash(args)
    card_ref = str(args.get("card_ref", ""))
    nonce = secrets.token_hex(16)
    mac = _token_hmac(
        secret=secret,
        session_id=session_id,
        tool=tool,
        args_hash=args_hash,
        card_ref=card_ref,
        expires_at=expires_at,
        nonce=nonce,
    )
    raw_token = f"{nonce}.{int(expires_at.timestamp())}.{mac}"
    token_hash = _hash_token(raw_token)
    final_idem_key = idem_key or secrets.token_urlsafe(16)

    record = Confirmation(
        token_hash=token_hash,
        session_id=session_id,
        tool=tool,
        args_hash=args_hash,
        expires_at=expires_at,
        used_at=None,
        idem_key=final_idem_key,
    )
    db.add(record)
    await db.flush()
    return raw_token, record


async def verify_and_consume_confirmation(
    db: AsyncSession,
    *,
    secret: str,
    raw_token: str,
    session_id: uuid.UUID,
    tool: str,
    args: dict[str, Any],
    idem_key: str,
) -> Confirmation:
    if not raw_token or raw_token.count(".") != 2:
        raise ConfirmationError("Malformed confirmation token")

    nonce, exp_str, mac = raw_token.split(".")
    try:
        exp_ts = int(exp_str)
    except ValueError as exc:
        raise ConfirmationError("Invalid token expiry") from exc

    now = datetime.now(UTC)
    if now.timestamp() > exp_ts:
        raise ConfirmationError("Confirmation token expired")

    args_hash = canonical_args_hash(args)
    card_ref = str(args.get("card_ref", ""))
    expected_mac = _token_hmac(
        secret=secret,
        session_id=session_id,
        tool=tool,
        args_hash=args_hash,
        card_ref=card_ref,
        expires_at=datetime.fromtimestamp(exp_ts, tz=UTC),
        nonce=nonce,
    )
    if not hmac.compare_digest(mac, expected_mac):
        raise ConfirmationError("Confirmation token signature mismatch")

    token_hash = _hash_token(raw_token)
    record = await db.scalar(select(Confirmation).where(Confirmation.token_hash == token_hash))
    if record is None:
        raise ConfirmationError("Confirmation token not found")
    if record.session_id != session_id:
        raise ConfirmationError("Confirmation token bound to different session")
    if record.tool != tool or record.args_hash != args_hash:
        raise ConfirmationError("Confirmation token arguments mismatch")
    if record.used_at is not None:
        raise ConfirmationError("Confirmation token already used")
    if record.idem_key != idem_key:
        raise ConfirmationError("Idempotency key mismatch")

    exp_db = record.expires_at
    if exp_db.tzinfo is None:
        exp_db = exp_db.replace(tzinfo=UTC)
    if now > exp_db:
        raise ConfirmationError("Confirmation token expired")

    record.used_at = now
    await db.flush()
    return record
