"""System prompt loader using versioned files in prompts/."""

from __future__ import annotations

from app.config_loader import load_prompt


def build_system_prompt(
    language: str, *, disclosure_spoken: bool = False, version: str | None = None
) -> tuple[str, str]:
    """Return (prompt_version, rendered_system_prompt)."""
    lang_label = {
        "en": "English",
        "hi": "Hindi (Devanagari)",
        "hinglish": "Hinglish",
        "te": "Telugu",
        "ta": "Tamil",
        "auto": "the caller's detected language (English, Hindi, Hinglish, Telugu, or Tamil)",
    }.get(language, "the caller's language")
    disclosure_note = (
        ""
        if disclosure_spoken
        else "At call start, briefly mention this is a simulated banking integration.\n"
    )
    ver, template = load_prompt("banking_agent", version=version)
    return ver, template.format(language_label=lang_label, disclosure_note=disclosure_note)
