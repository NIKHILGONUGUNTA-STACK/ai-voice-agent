"""Output guard blocking unmasked numbers and unconfirmed success claims."""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.policy.masking import contains_long_digit_run, redact_digits

_SUCCESS_CLAIM_PATTERNS = [
    re.compile(r"\b(?:card|debit card)\s+(?:is|has been|was)\s+(?:blocked|disabled|enabled)\b", re.IGNORECASE),
    re.compile(r"\bsuccessfully\s+(?:blocked|disabled|enabled|updated)\b", re.IGNORECASE),
    re.compile(r"(?:ब्लॉक|बंद|चालू)\s+(?:कर दिया गया|हो गया)", re.IGNORECASE),
    re.compile(r"\b(?:block|disable|enable)\s+kar\s+diya\b", re.IGNORECASE),
]


@dataclass(frozen=True)
class GuardResult:
    text: str
    blocked: bool
    reason: str | None = None


_ISO_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
_CURRENCY_AMOUNT = re.compile(r"\b\d+\.\d{2}\b")


def output_guard(
    text: str,
    *,
    write_executed_this_turn: bool,
    language: str = "en",
) -> GuardResult:
    # 1. Block unconfirmed success claims
    if not write_executed_this_turn:
        for pat in _SUCCESS_CLAIM_PATTERNS:
            if pat.search(text):
                if language == "hi":
                    fallback = "मैं यह कार्रवाई अभी सत्यापित नहीं कर पाया। कृपया पुष्टि के बाद पुनः प्रयास करें या मैं आपको एजेंट से जोड़ सकता हूँ।"
                elif language == "hinglish":
                    fallback = "Main yeh action abhi verify nahi kar paya. Kripya confirm karein ya main aapko agent se connect kar sakta hoon."
                else:
                    fallback = "I could not verify that action yet. Please confirm first, or I can connect you to a human agent."
                return GuardResult(text=fallback, blocked=True, reason="unconfirmed_success_claim")

    # 2. Mask any long digit runs (5+ digits), ignoring formatted ISO dates and decimal currency amounts
    sanitized_for_check = _CURRENCY_AMOUNT.sub("", _ISO_DATE.sub("", text))
    if contains_long_digit_run(sanitized_for_check, min_digits=5):
        return GuardResult(
            text=redact_digits(text),
            blocked=True,
            reason="unmasked_digits_in_output",
        )

    return GuardResult(text=text, blocked=False)
