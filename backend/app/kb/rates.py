"""Structured rates lookup from data/kb/rates.json."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


class RatesLookup:
    def __init__(self, rates_path: Path) -> None:
        self.rates_path = rates_path
        self._data: dict[str, Any] = {"as_of": "", "rates": []}
        if rates_path.exists():
            self._data = json.loads(rates_path.read_text(encoding="utf-8"))

    @property
    def as_of(self) -> str:
        return str(self._data.get("as_of", ""))

    def get_rate(self, product: str, tenor: str | None = None) -> dict[str, Any]:
        prod_q = product.strip().lower()
        tenor_q = tenor.strip().lower() if tenor else None
        matches: list[dict[str, Any]] = []
        for row in self._data.get("rates", []):
            row_prod = str(row.get("product", "")).lower()
            row_tenor = str(row.get("tenor", "")).lower()
            if (prod_q in row_prod or row_prod in prod_q) and (
                tenor_q is None or tenor_q in row_tenor or row_tenor in tenor_q
            ):
                matches.append(row)

        if not matches:
            return {
                "found": False,
                "as_of": self.as_of,
                "rates": [],
                "message": "No matching rate found in approved rates table.",
            }
        return {
            "found": True,
            "as_of": self.as_of,
            "rates": matches,
        }
