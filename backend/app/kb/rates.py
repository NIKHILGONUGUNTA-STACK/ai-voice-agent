"""Structured rates lookup from data/kb/rates.json."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, ClassVar


class RatesLookup:
    def __init__(self, rates_path: Path) -> None:
        self.rates_path = rates_path
        self._data: dict[str, Any] = {"effective_date": "", "rows": []}
        if rates_path.exists():
            self._data = json.loads(rates_path.read_text(encoding="utf-8"))

    @property
    def as_of(self) -> str:
        return str(self._data.get("effective_date") or self._data.get("as_of") or "")

    _ALIASES: ClassVar[dict[str, str]] = {
        "fd": "fixed deposit",
        "td": "fixed deposit",
        "term deposit": "fixed deposit",
        "savings": "savings account",
    }

    def get_rate(self, product: str, tenor: str | None = None) -> dict[str, Any]:
        prod_q = product.strip().lower()
        prod_q = self._ALIASES.get(prod_q, prod_q)
        tenor_q = tenor.strip().lower() if tenor else None
        rows = self._data.get("rows") or self._data.get("rates") or []
        product_matches: list[dict[str, Any]] = []
        matches: list[dict[str, Any]] = []

        for row in rows:
            row_prod = str(row.get("product", "")).lower()
            row_cat = str(row.get("category", "")).lower()
            row_tenor = str(row.get("tenor") or row.get("tenor_months") or "").lower()
            if prod_q in row_prod or row_prod in prod_q or prod_q in row_cat:
                normalized = dict(row)
                if "rate" not in normalized and "value" in normalized:
                    unit = normalized.get("unit", "")
                    suffix = "%" if unit == "percent" else f" {unit}".rstrip()
                    normalized["rate"] = f"{normalized['value']}{suffix}"
                product_matches.append(normalized)
                if tenor_q is None or tenor_q in row_tenor or row_tenor in tenor_q:
                    matches.append(normalized)

        # If product matched but tenor string didn't substring-match (e.g. "12 months" vs "1 year to < 2 years"),
        # return all product rows so the LLM can pick the exact tenor from the table.
        if not matches and product_matches:
            matches = product_matches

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
