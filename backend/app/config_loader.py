"""Cached YAML and versioned prompt loaders for config/ and prompts/."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from app.config import get_settings

_REPO_ROOT = Path(__file__).resolve().parents[2]


def _resolve_dir(configured: Path, fallback_name: str) -> Path:
    if configured.exists():
        return configured
    candidate = _REPO_ROOT / fallback_name
    return candidate if candidate.exists() else configured


def _config_dir() -> Path:
    return _resolve_dir(get_settings().config_dir, "config")


def _prompts_dir() -> Path:
    return _resolve_dir(get_settings().prompts_dir, "prompts")


@lru_cache
def _load_yaml(path_str: str) -> dict[str, Any]:
    path = Path(path_str)
    if not path.exists():
        return {}
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def load_confirmation_phrases(language: str) -> dict[str, list[str]]:
    lang = language if language in ("en", "hi", "hinglish") else "en"
    data = _load_yaml(str(_config_dir() / "locales" / lang / "confirmation.yaml"))
    return {
        "confirm": [str(x) for x in data.get("confirm", [])],
        "deny": [str(x) for x in data.get("deny", [])],
    }


def load_all_confirmation_phrases() -> tuple[list[str], list[str]]:
    confirm: list[str] = []
    deny: list[str] = []
    for lang in ("en", "hi", "hinglish"):
        cat = load_confirmation_phrases(lang)
        confirm.extend(cat["confirm"])
        deny.extend(cat["deny"])
    return confirm, deny


def load_messages(language: str) -> dict[str, Any]:
    lang = language if language in ("en", "hi", "hinglish") else "en"
    return _load_yaml(str(_config_dir() / "locales" / lang / "messages.yaml"))


def get_message(language: str, key: str, **kwargs: Any) -> str:
    msgs = load_messages(language)
    parts = key.split(".")
    val: Any = msgs
    for part in parts:
        if isinstance(val, dict) and part in val:
            val = val[part]
        else:
            val = ""
            break
    if not isinstance(val, str):
        return ""
    return val.format(**kwargs) if kwargs else val


def load_routing_rules() -> dict[str, Any]:
    return _load_yaml(str(_config_dir() / "routing.yaml"))


def load_policy_rules() -> dict[str, Any]:
    return _load_yaml(str(_config_dir() / "policy.yaml"))


def load_intents_config() -> dict[str, Any]:
    return _load_yaml(str(_config_dir() / "intents.yaml"))


@lru_cache
def load_prompt(name: str, version: str | None = None) -> tuple[str, str]:
    ver = version or get_settings().prompt_version
    path = _prompts_dir() / f"{name}.{ver}.md"
    if not path.exists():
        raise FileNotFoundError(f"Prompt file not found: {path}")
    return ver, path.read_text(encoding="utf-8")
