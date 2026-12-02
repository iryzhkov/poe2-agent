"""Representative drops derived from the compiled filter's actual conditions."""

from .filter_store import base_fields
from .filters import FilterItem, RARITIES, block_matches

NUMBERS = {
    "ItemLevel": "item_level", "AreaLevel": "area_level", "DropLevel": "drop_level",
    "Quality": "quality", "Sockets": "sockets", "StackSize": "stack_size",
    "WaystoneTier": "waystone_tier", "UnidentifiedItemTier": "unidentified_tier",
    "BaseArmour": "base_armour", "BaseEvasion": "base_evasion", "BaseEnergyShield": "base_energy_shield",
}
FLAGS = {"Identified": "identified", "Corrupted": "corrupted", "Mirrored": "mirrored"}


def generated_samples(compiled, game):
    """Yield a matching drop per generated block, retaining the matched rarity."""
    for block in compiled.blocks:
        if not (block.comment or "").startswith("poe2-agent rule: policy-"):
            continue
        base_line, class_line = block.get("BaseType"), block.get("Class")
        names = base_line.values if base_line else []
        classes = class_line.values if class_line else []
        def accepts(line, values, actual):
            if not values:
                return True
            if line.op == "!=":
                return actual.lower() not in {value.lower() for value in values}
            return any(value.lower() == actual.lower() if line.op == "==" else value.lower() in actual.lower()
                       for value in values)

        candidates = [base for base in game.bases
                      if accepts(base_line, names, base["name"]) and accepts(class_line, classes, base["itemClass"])]
        base = candidates[0] if candidates else None
        positive = class_line is not None and class_line.op != "!="
        item = FilterItem(base["itemClass"] if base else classes[0] if classes and positive else "Stackable Currency",
                          base["name"] if base else names[0] if names else "Example",
                          **(base_fields(base) if base else {}))
        item.area_level = 1
        if item.item_class == "Waystones" or "Tablet" in item.item_class:
            item.area_level = max(65, item.area_level)
            item.waystone_tier = 1 if item.item_class == "Waystones" else 0
        for line in block.conditions:
            key, values, op = line.keyword, line.values, line.op
            if key in NUMBERS and values:
                value = int(values[0])
                amount = value + (1 if op == ">" else -1 if op == "<" else 0)
                if key == "AreaLevel" and op in (">", ">="):
                    amount = max(item.area_level, amount)
                setattr(item, NUMBERS[key], amount)
            elif key in FLAGS:
                setattr(item, FLAGS[key], str(values[0]).lower() == "true")
            elif key == "Rarity":
                index = RARITIES.index(values[0])
                item.rarity = RARITIES[index + (1 if op == ">" else -1 if op == "<" else 0)]
            elif key == "HasExplicitMod":
                item.explicit_mods.extend(value for value in values if not value.isdigit())
        if block_matches(block, item)[0]:
            item.label = block.comment
            yield item
