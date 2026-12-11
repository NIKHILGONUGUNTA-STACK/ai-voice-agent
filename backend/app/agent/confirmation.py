"""Constrained confirmation classifier driven by config/locales/*/confirmation.yaml."""

from __future__ import annotations

import re
from enum import StrEnum

from app.config_loader import load_all_confirmation_phrases


class ConfirmationVerdict(StrEnum):
    CONFIRM = "CONFIRM"
    DENY = "DENY"
    OTHER = "OTHER"


def classify_confirmation(text: str) -> ConfirmationVerdict:
    norm = re.sub(r"[^\w\s\u0900-\u097F']", " ", text.lower()).strip()
    if not norm:
        return ConfirmationVerdict.OTHER

    confirm_phrases, deny_phrases = load_all_confirmation_phrases()
    tokens = set(norm.split())
    has_deny = any((p in norm if " " in p else p in tokens) for p in deny_phrases)
    has_confirm = any((p in norm if " " in p else p in tokens) for p in confirm_phrases)

    if has_deny and has_confirm:
        return ConfirmationVerdict.OTHER
    if has_deny:
        return ConfirmationVerdict.DENY
    if has_confirm:
        return ConfirmationVerdict.CONFIRM
    return ConfirmationVerdict.OTHER
