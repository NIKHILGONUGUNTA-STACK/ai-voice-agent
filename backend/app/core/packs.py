"""Vertical Pack manifest and registry for the industry-neutral core."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.core.connector import BaseConnector


@dataclass(frozen=True)
class PackManifest:
    pack_id: str
    version: str
    display_name: str
    vertical: str
    tools: tuple[str, ...]
    connector_factory: Callable[[Any], BaseConnector]
    kb_dir: Path | None = None
    rates_path: Path | None = None
    default_department: str = "General Support"
    metadata: dict[str, Any] = field(default_factory=dict)


class PackRegistry:
    """In-process registry of installed vertical packs."""

    def __init__(self) -> None:
        self._packs: dict[str, PackManifest] = {}

    def register(self, manifest: PackManifest) -> None:
        self._packs[manifest.pack_id] = manifest

    def get(self, pack_id: str) -> PackManifest:
        if pack_id not in self._packs:
            raise KeyError(f"Vertical pack {pack_id!r} is not registered")
        return self._packs[pack_id]

    def list_packs(self) -> list[dict[str, Any]]:
        return [
            {
                "pack_id": p.pack_id,
                "version": p.version,
                "display_name": p.display_name,
                "vertical": p.vertical,
                "tools": list(p.tools),
                "default_department": p.default_department,
            }
            for p in self._packs.values()
        ]


PACK_REGISTRY = PackRegistry()
