"""The plan's primary cost measure: token counts by class x the official per-model price (pricing.json)."""
from __future__ import annotations

import json
from pathlib import Path

TABLE = json.loads((Path(__file__).resolve().parent / "pricing.json").read_text())
CLASSES = tuple(TABLE["classes"])


def zero_usage() -> dict[str, int]:
    return {c: 0 for c in CLASSES}


def cost(usage_by_model: dict[str, dict[str, int]]) -> tuple[float, list[str]]:
    """(dollars, models the table has no price for). Unpriced models add nothing, and are reported."""
    total, unpriced = 0.0, []
    for model, usage in usage_by_model.items():
        price = TABLE["models"].get(model)
        if price is None:
            unpriced.append(model)
            continue
        total += sum(usage.get(c, 0) * price[c] for c in CLASSES) / 1e6
    return total, sorted(unpriced)


def source() -> dict:
    return {"url": TABLE["source"], "fetched": TABLE["fetched"]}
