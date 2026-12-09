"""Constrained confirmation classifier for English, Hindi, and Hinglish."""

from __future__ import annotations

import re
from enum import StrEnum


class ConfirmationVerdict(StrEnum):
    CONFIRM = "CONFIRM"
    DENY = "DENY"
    OTHER = "OTHER"


_CONFIRM_PHRASES = (
    "yes",
    "yeah",
    "yep",
    "confirm",
    "confirmed",
    "proceed",
    "go ahead",
    "do it",
    "ok",
    "okay",
    "sure",
    "haan",
    "haanji",
    "hanji",
    "ha",
    "kar do",
    "kardo",
    "kar dijiye",
    "theek hai",
    "thik hai",
    "aage badho",
    "हाँ",
    "हां",
    "जी",
    "कर दो",
    "कर दीजिए",
    "ठीक है",
    "आगे बढ़ो",
)

_DENY_PHRASES = (
    "no",
    "nope",
    "cancel",
    "stop",
    "don't",
    "do not",
    "abort",
    "nahi",
    "nahin",
    "na",
    "mat",
    "mat karo",
    "ruko",
    "ruk jao",
    "नहीं",
    "मत करो",
    "रुको",
    "रद्द",
)


def classify_confirmation(text: str) -> ConfirmationVerdict:
    norm = re.sub(r"[^\w\s\u0900-\u097F']", " ", text.lower()).strip()
    if not norm:
        return ConfirmationVerdict.OTHER

    tokens = set(norm.split())
    has_deny = any(
        (p in norm if " " in p else p in tokens) for p in _DENY_PHRASES
    )
    has_confirm = any(
        (p in norm if " " in p else p in tokens) for p in _CONFIRM_PHRASES
    )

    # Negation always wins or forces re-ask if ambiguous
    if has_deny and has_confirm:
        return ConfirmationVerdict.OTHER
    if has_deny:
        return ConfirmationVerdict.DENY
    if has_confirm:
        return ConfirmationVerdict.CONFIRM
    return ConfirmationVerdict.OTHER
