"""Identifier masking and transcript digit redaction."""

from __future__ import annotations

import re

# Matches digit runs of 4 or more (optionally separated by spaces or hyphens)
# that look like PINs, CVVs, OTPs, card numbers, or account numbers.
_SENSITIVE_DIGIT_RUN = re.compile(r"(?<!\d)\d(?:[ -]?\d){3,}(?!\d)")


def mask_last4(value: str) -> str:
    """Return only the last 4 digits of an account or card identifier."""
    digits = "".join(ch for ch in str(value) if ch.isdigit())
    if not digits:
        return "****"
    return digits[-4:].zfill(4)


def mask_mobile(mobile: str) -> str:
    """Mask mobile number keeping only the last 4 digits."""
    return f"******{mask_last4(mobile)}"


def redact_digits(text: str) -> str:
    """Redact digit runs of 4+ digits before storage or LLM processing."""
    def _replace(match: re.Match[str]) -> str:
        digits_only = "".join(ch for ch in match.group(0) if ch.isdigit())
        if len(digits_only) >= 4:
            return "[REDACTED_DIGITS]"
        return match.group(0)

    return _SENSITIVE_DIGIT_RUN.sub(_replace, text)


def contains_long_digit_run(text: str, min_digits: int = 5) -> bool:
    """Return True if text contains a contiguous/spaced digit run >= min_digits."""
    for match in _SENSITIVE_DIGIT_RUN.finditer(text):
        digits_only = "".join(ch for ch in match.group(0) if ch.isdigit())
        if len(digits_only) >= min_digits:
            return True
    return False
