"""Output guard blocking unmasked numbers and unconfirmed success claims."""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.config_loader import get_message
from app.policy.masking import contains_long_digit_run, redact_digits

_SUCCESS_CLAIM_PATTERNS = [
    re.compile(r"\b(?:card|debit card)\s+(?:is|has been|was)\s+(?:blocked|disabled|enabled)\b", re.IGNORECASE),
    re.compile(r"\bsuccessfully\s+(?:blocked|disabled|enabled|updated)\b", re.IGNORECASE),
    re.compile(r"(?:ब्लॉक|बंद|चालू)\s+(?:कर दिया गया|हो गया)", re.IGNORECASE),
    re.compile(r"\b(?:block|disable|enable)\s+kar\s+diya\b", re.IGNORECASE),
]

_ISO_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
_CURRENCY_AMOUNT = re.compile(r"\b\d+\.\d{2}\b")


@dataclass(frozen=True)
class GuardResult:
    text: str
    blocked: bool
    reason: str | None = None


def output_guard(
    text: str,
    *,
    write_executed_this_turn: bool,
    language: str = "en",
) -> GuardResult:
    if not write_executed_this_turn:
        for pat in _SUCCESS_CLAIM_PATTERNS:
            if pat.search(text):
                fallback = get_message(language, "guard_unconfirmed")
                return GuardResult(text=fallback, blocked=True, reason="unconfirmed_success_claim")

    sanitized_for_check = _CURRENCY_AMOUNT.sub("", _ISO_DATE.sub("", text))
    if contains_long_digit_run(sanitized_for_check, min_digits=5):
        return GuardResult(
            text=redact_digits(text),
            blocked=True,
            reason="unmasked_digits_in_output",
        )

    return GuardResult(text=text, blocked=False)
