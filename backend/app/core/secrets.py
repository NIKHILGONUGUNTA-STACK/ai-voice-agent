"""Tenant-scoped secret encryption vault (never store plaintext credentials in AgentSpec or logs)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import os


class SecretVaultError(Exception):
    """Raised when a secret cannot be encrypted or decrypted (e.g., wrong tenant or tampered)."""


class TenantSecretVault:
    """Authenticated encryption for per-tenant connector credentials bound to tenant_id."""

    _VERSION = b"\x01"
    _NONCE_LEN = 16
    _TAG_LEN = 32

    def __init__(self, master_secret: str) -> None:
        if not master_secret:
            raise ValueError("master_secret must be non-empty")
        self._master_key = hashlib.sha256(master_secret.encode("utf-8")).digest()

    def _derive_tenant_key(self, tenant_id: str) -> bytes:
        return hmac.new(
            self._master_key,
            f"tenant-secret-v1:{tenant_id}".encode(),
            hashlib.sha256,
        ).digest()

    @staticmethod
    def _keystream(key: bytes, nonce: bytes, length: int) -> bytes:
        blocks: list[bytes] = []
        counter = 0
        while sum(len(b) for b in blocks) < length:
            ctr_bytes = counter.to_bytes(4, "big")
            blocks.append(hmac.new(key, nonce + ctr_bytes, hashlib.sha256).digest())
            counter += 1
        return b"".join(blocks)[:length]

    def encrypt(self, tenant_id: str, plaintext: str) -> str:
        """Encrypt plaintext bound to tenant_id; returns URL-safe base64 token."""
        if not tenant_id:
            raise SecretVaultError("tenant_id is required")
        key = self._derive_tenant_key(tenant_id)
        nonce = os.urandom(self._NONCE_LEN)
        pt_bytes = plaintext.encode("utf-8")
        stream = self._keystream(key, nonce, len(pt_bytes))
        ct = bytes(a ^ b for a, b in zip(pt_bytes, stream, strict=True))
        aad = tenant_id.encode("utf-8")
        tag = hmac.new(key, self._VERSION + nonce + aad + ct, hashlib.sha256).digest()
        return base64.urlsafe_b64encode(self._VERSION + nonce + tag + ct).decode("ascii")

    def decrypt(self, tenant_id: str, token: str) -> str:
        """Decrypt token and verify tenant_id binding + integrity tag."""
        if not tenant_id or not token:
            raise SecretVaultError("tenant_id and token are required")
        try:
            raw = base64.urlsafe_b64decode(token.encode("ascii"))
        except Exception as exc:
            raise SecretVaultError("Malformed secret token") from exc
        min_len = 1 + self._NONCE_LEN + self._TAG_LEN
        if len(raw) < min_len or raw[0:1] != self._VERSION:
            raise SecretVaultError("Unsupported secret token format")
        nonce = raw[1 : 1 + self._NONCE_LEN]
        tag = raw[1 + self._NONCE_LEN : min_len]
        ct = raw[min_len:]
        key = self._derive_tenant_key(tenant_id)
        aad = tenant_id.encode("utf-8")
        expected = hmac.new(key, self._VERSION + nonce + aad + ct, hashlib.sha256).digest()
        if not hmac.compare_digest(tag, expected):
            raise SecretVaultError("Secret authentication failed or tenant mismatch")
        stream = self._keystream(key, nonce, len(ct))
        pt_bytes = bytes(a ^ b for a, b in zip(ct, stream, strict=True))
        return pt_bytes.decode("utf-8")
