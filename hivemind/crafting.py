"""Blender recipes (BSS wiki "Blender" page, read 2026-12-06) and what your scanned items can make.
Report only: nothing here crafts anything."""
import re

_RAW = [
    ("Red Extract", "10 Royal Jellies50 Strawberries"), ("Blue Extract", "10 Royal Jellies50 Blueberries"),
    ("Enzymes", "10 Royal Jellies50 Pineapples"), ("Oil", "10 Royal Jellies50 Sunflower Seeds"),
    ("Glue", "10 Royal Jellies50 Gumdrops"), ("Tropical Drink", "10 Coconuts2 Enzymes2 Oils"),
    ("Gumdrops", "3 Pineapples3 Strawberries3 Blueberries"), ("Moon Charm", "1 Royal Jelly5 Pineapples5 Gumdrops"),
    ("Glitter", "25 Moon Charms1 Magic Bean"), ("Star Jelly", "100 Royal Jellies3 Glitter"),
    ("Purple Potion", "3 Neonberries3 Red Extracts3 Blue Extracts3 Glues"),
    ("Soft Wax", "5 Honeysuckles1 Oil1 Enzymes10 Royal Jellies"),
    ("Hard Wax", "3 Soft Waxes3 Enzymes33 Bitterberries33 Royal Jellies"),
    ("Swirled Wax", "3 Hard Waxes9 Soft Waxes6 Purple Potions3,333 Royal Jellies"),
    ("Caustic Wax", "5 Hard Waxes5 Enzymes25 Neonberries5,252 Royal Jellies"),
    ("Field Dice", "1 Soft Wax1 Whirligig1 Red Extract1 Blue Extract"),
    ("Smooth Dice", "3 Field Dice3 Soft Waxes3 Whirligigs3 Oils"),
    ("Loaded Dice", "3 Smooth Dice3 Hard Waxes3 Oils1 Glue"),
    ("Super Smoothie", "3 Neonberries3 Star Jellies3 Purple Potions6 Tropical Drinks"),
    ("Turpentine", "10 Super Smoothies10 Caustic Waxes100 Star Jellies1,000 Honeysuckles"),
]
# wiki plural -> the name the inventory uses
_SINGULAR = {"Royal Jellies": "Royal Jelly", "Strawberries": "Strawberry", "Blueberries": "Blueberry",
             "Pineapples": "Pineapple", "Sunflower Seeds": "Sunflower Seed", "Coconuts": "Coconut",
             "Oils": "Oil", "Moon Charms": "Moon Charm", "Star Jellies": "Star Jelly", "Neonberries": "Neonberry",
             "Red Extracts": "Red Extract", "Blue Extracts": "Blue Extract", "Glues": "Glue",
             "Honeysuckles": "Honeysuckle", "Soft Waxes": "Soft Wax", "Hard Waxes": "Hard Wax",
             "Bitterberries": "Bitterberry", "Purple Potions": "Purple Potion", "Whirligigs": "Whirligig",
             "Tropical Drinks": "Tropical Drink", "Super Smoothies": "Super Smoothie",
             "Caustic Waxes": "Caustic Wax"}


def _parse(s):
    out = {}
    for n, name in re.findall(r"([\d,]+)\s+(\D+?)(?=[\d]|$)", s):
        name = name.strip()
        out[_SINGULAR.get(name, name)] = int(n.replace(",", ""))
    return out


RECIPES = {result: _parse(ing) for result, ing in _RAW}


def craftable(items):
    """{result: times you could craft it now} for recipes you have every ingredient for (scan counts;
    items whose count couldn't be read count as 0)."""
    out = {}
    for result, need in RECIPES.items():
        n = min((items.get(k) or 0) // v for k, v in need.items())
        if n:
            out[result] = n
    return out


def missing(items, result):
    """{ingredient: how many more you need} for one craft of `result`."""
    return {k: v - (items.get(k) or 0) for k, v in RECIPES[result].items() if (items.get(k) or 0) < v}


def plan(items, name, need, depth=0):
    """What it takes to have `need` of `name`: {"name", "need", "have", "craft" (how many to make), "can" (how
    many your items make now), "parts": [the same for each ingredient]}. An ingredient you're short of that is
    itself craftable is broken down too (What Next? crafting, owner 2026-12-09).
    ponytail: each branch counts your items on its own, so two branches using the same item (Royal Jelly in
    many recipes) can both look covered; a shared budget would fix that if it matters."""
    have = items.get(name) or 0
    node = {"name": name, "need": need, "have": have, "craft": 0, "can": 0, "parts": []}
    if name in RECIPES and have < need and depth < 4:
        node["craft"] = need - have
        node["can"] = min((items.get(k) or 0) // v for k, v in RECIPES[name].items())
        node["parts"] = [plan(items, k, v * node["craft"], depth + 1) for k, v in RECIPES[name].items()]
    return node


if __name__ == "__main__":  # self-check: python -m hivemind.crafting
    t = plan({"Royal Jelly": 100, "Blueberry": 10}, "Purple Potion", 2)
    assert t["craft"] == 2 and {p["name"] for p in t["parts"]} == {"Neonberry", "Red Extract", "Blue Extract", "Glue"}
    be = next(p for p in t["parts"] if p["name"] == "Blue Extract")
    assert be["need"] == 6 and be["craft"] == 6 and next(p for p in be["parts"] if p["name"] == "Blueberry")["need"] == 300
    assert plan({"Glue": 5}, "Glue", 3)["parts"] == []  # already have enough: nothing to break down
    print("crafting ok")
