"""Amulet anoints ranked by what they add to the build, with the price of their Distilled Emotions."""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from typing import Any

from . import economy

# Recipes name an emotion by its last word. The Ancient variants only work on Time-Lost jewels, so
# their prices must never stand in for the emotions an amulet takes.
EMOTION = re.compile(r"(?:(?:Diluted|Concentrated|Potent) )?Liquid (\w+)")


def emotion_prices(snapshot: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Price rows by recipe word, such as Fear for Concentrated Liquid Fear."""
    found = {}
    for name, item in snapshot["items"].items():
        match = EMOTION.fullmatch(name)
        if match and item.get("category") == "Delirium":
            found[match[1]] = item
    return found


def suggest(call: Callable[..., dict[str, Any]], metrics: list[str] | None = None, limit: int = 15,
            max_divine: float | None = None, query: str | None = None,
            league: str | None = None) -> dict[str, Any]:
    """Rank anointable notables through the engine and price their recipes from poe.ninja."""
    if max_divine is not None and not (math.isfinite(max_divine) and max_divine > 0):
        raise ValueError("max_divine must be a positive number of Divine Orbs.")
    snapshot: dict[str, Any] = {}
    problem = None
    try:
        snapshot = economy.prices(league, types=["Delirium"])
        emotions = emotion_prices(snapshot)
        if not emotions:
            problem = f"poe.ninja has no Distilled Emotion prices for {snapshot['league']}."
    except RuntimeError as error:
        emotions, problem = {}, str(error)
    if problem and max_divine is not None:
        raise RuntimeError(f"Cannot apply a budget without prices. {problem}")
    result = call("tree_suggest", source="anoint", metrics=metrics, limit=limit, query=query,
                  maxDivine=max_divine, emotionPrices={word: item["divine"] for word, item in emotions.items()})
    for row in result["results"]:
        row["recipe"] = [emotions[word]["name"] if word in emotions else word for word in row["recipe"]]
    if problem:
        result["prices"] = {"error": problem}
        return result
    result["prices"] = {
        "league": snapshot["league"], "fetched": snapshot["fetched"],
        "stale": "stale" in snapshot.get("cacheStatus", {}).values(),
        "divineEach": {item["name"]: item["divine"]
                       for item in sorted(emotions.values(), key=lambda item: -item["divine"])},
    }
    return result
