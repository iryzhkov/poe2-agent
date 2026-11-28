"""Models for skill mechanics that Path of Building does not calculate.

Each model recognises a skill from the stats PoB reports for the main skill and
returns its own damage and timing analysis next to PoB's number.
"""

from __future__ import annotations

from typing import Any

from . import fusillade

MODELS = [
    (fusillade.applies, fusillade.analyze_skill, fusillade.DESCRIPTION),
]


def describe_models() -> list[str]:
    return [description for _, _, description in MODELS]


def analyze_main_skill(skill: dict[str, Any], overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    overrides = {k: v for k, v in (overrides or {}).items() if v is not None}
    for applies, analyze, _ in MODELS:
        if applies(skill):
            return analyze(skill, overrides)
    return {
        "skill": skill.get("name"),
        "model": None,
        "note": "No special-mechanic model applies to this skill, so PoB's numbers stand as calculated.",
        "knownModels": describe_models(),
    }
