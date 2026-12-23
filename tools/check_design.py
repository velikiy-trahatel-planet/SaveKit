"""Check the published design and fixtures. Python 3.9+, standard library only."""
import json
import math
import re
import sys
from collections import Counter
from pathlib import Path
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
EXAMPLES = ROOT / "examples"


def check(ok, message):
    if not ok:
        raise ValueError(message)


def unique(items):
    result = {}
    for key, value in items:
        check(key not in result, f"Duplicate key: {key}")
        result[key] = value
    return result


def read_json(path):
    return json.loads(path.read_text("utf-8"), object_pairs_hook=unique)


def inventory(value):
    if not isinstance(value, list):
        return False
    for row in value:
        if not isinstance(row, dict) or set(row) != {"item", "count"}:
            return False
        if not isinstance(row["item"], str) or not row["item"].strip():
            return False
        if type(row["count"]) is not int or row["count"] <= 0:
            return False
    return True


def number(x):
    return type(x) in (int, float) and math.isfinite(x)


ADAPTERS = {
    "int": lambda v: type(v) is int,
    "bool": lambda v: type(v) is bool,
    "float": number,
    "vector2": lambda v: isinstance(v, list) and len(v) == 2 and all(map(number, v)),
    "inventory.v1": inventory,
}


def check_examples():
    config = read_json(EXAMPLES / "bindings.json")
    versions = unique((p["key"], p["version"]) for p in config["profiles"])
    rules = {k: {} for k in versions}
    for binding in config["bindings"]:
        profile, obj = binding["profile"], binding["id"]
        check(obj and obj not in rules[profile], f"Invalid or duplicate ID: {obj}")
        mapping = unique((r["key"], r) for r in binding["rules"])
        check(mapping, f"Empty active binding: {obj}")
        excluded = set(binding.get("excluded", []))
        for key, rule in mapping.items():
            check(rule["property"] not in excluded, f"Excluded property: {obj}/{key}")
            check(rule["adapterId"] in ADAPTERS, f"Unknown adapter: {obj}/{key}")
        rules[profile][obj] = mapping

    for profile, version in versions.items():
        snapshot = read_json(EXAMPLES / f"{profile}.A.json")
        check(snapshot["profile"] == profile and type(snapshot["version"]) is int
              and snapshot["version"] == version, f"Profile mismatch: {profile}")
        entries = unique((e["id"], e["fields"]) for e in snapshot["objects"])
        check(entries and entries.keys() == rules[profile].keys(), f"ID mismatch: {profile}")
        for obj, fields in entries.items():
            # These complete reference saves contain every selected field.
            # Loading an older save may omit an optional field.
            check(fields.keys() == rules[profile][obj].keys(), f"Field mismatch: {obj}")
            for key, value in fields.items():
                adapter = rules[profile][obj][key]["adapterId"]
                check(ADAPTERS[adapter](value), f"Wrong type: {obj}/{key} ({adapter})")

    positive = read_json(EXAMPLES / "world.A.json")
    invalid = read_json(EXAMPLES / "invalid-lamp.json")
    lamp = next(i for i in positive["objects"] if i["id"] == "lamp.01")
    check(lamp["fields"]["on"] is True, "Expected a lit lamp in world.A")
    lamp["fields"]["on"] = "да"
    check(invalid == positive and not ADAPTERS["bool"]("да"), "Expected only lamp.01/on to fail")
    return len(versions)


def relation(cell):
    style = dict(x.split("=", 1) for x in cell.get("style", "").split(";") if "=" in x)
    tail, tip = style.get("startArrow"), style.get("endArrow")
    dashed = style.get("dashed") == "1"
    if dashed:
        check(tip in ("block", "open"), "Unknown UML arrow")
        if tip == "block":
            check(style.get("endFill") == "0", "Expected a hollow interface triangle")
        return ("implementation" if tip == "block" else "dependency", None, None)
    if tail == "diamond":
        check(style.get("startFill") == "1", "Expected a filled composition diamond")
        kind = "Композиция"
    else:
        check(tip == "open", "Unsupported association")
        kind = "Ассоциация"
    return kind, cell.get("sourceMultiplicity"), cell.get("targetMultiplicity")


def read_diagrams():
    diagrams = {}
    for filename in ["SaveKit_UML.drawio", "SaveKit.drawio"]:
        for page in ET.parse(DOCS / filename).iter("diagram"):
            name = page.get("id")
            check(name not in diagrams, f"Duplicate page: {name}")
            cells = list(page.iter("mxCell"))
            ids = unique((cell.get("id"), cell) for cell in cells)
            groups = {i for i, cell in ids.items() if cell.get("style", "").startswith("group;")}
            links = []
            for cell in cells:
                if cell.get("source") or cell.get("target"):
                    pair = cell.get("source"), cell.get("target")
                    check(set(pair) <= groups, f"{name}: unknown endpoint {pair}")
                    links.append((pair, relation(cell)))
            svg = ET.parse(DOCS / f"{name}.svg")
            visible = [el.text for el in svg.iter() if el.tag.endswith("}text")]
            labels = [el.get("value") for el in cells if el.get("value")]
            check(Counter(visible) == Counter(labels), f"draw.io / SVG label mismatch: {name}")
            multiplicities = Counter(n for _, (_, a, b) in links for n in (a, b) if n)
            for n, count in multiplicities.items():
                check(labels.count(n) == count, f"{name}: displayed multiplicities for {n}")
            diagrams[name] = groups, unique(links), labels
    return diagrams


def check_design():
    pages = read_diagrams()
    check(set(pages) == {"overview", "editor", "runtime", "sequence"}, "Unexpected diagram set")
    types, links, _ = pages["overview"]
    check(types == pages["editor"][0] | pages["runtime"][0], "Missing type in detail views")
    detail = {}
    for page in ("editor", "runtime"):
        for pair, entry in pages[page][1].items():
            check(links.get(pair) == entry, f"{page}: inconsistent relation {pair}")
            detail[pair] = entry
    check(links == detail, f"Missing detailed relations: {links.keys() - detail.keys()}")

    readme = (ROOT / "README.md").read_text("utf-8")
    roles = re.findall(r"^\| `([A-Z]\w*)` \|", readme, re.M)
    check(Counter(roles) == Counter(types), f"README type mismatch: {set(roles) ^ types}")
    contracts = (DOCS / "contracts.md").read_text("utf-8")
    table = []
    for line in contracts.splitlines():
        columns = [c.strip(" `") for c in line.strip("|").split("|")]
        if len(columns) == 6 and columns[2] in ("Композиция", "Ассоциация"):
            a, left, kind, right, b, _ = columns
            table.append(((a, b), (kind, left, right)))
    spec = unique(table)
    actual = {pair: entry for pair, entry in links.items() if entry[1] or entry[2]}
    check(spec == actual, f"Contract mismatch: {spec.items() ^ actual.items()}")
    calls = pages["sequence"][2]
    expected = [
        'Save("A", "world", 1)', 'ForProfile("world", 1)', 'Capture()',
        'Encode(snapshot)', 'Write("A", "world", data)',
        'Load("A", "world", 1)', 'ForProfile("world", 1)', 'Read("A", "world")',
        'Decode(data)', 'PrepareRestore(s)',
    ]
    check([c for c in calls if c in expected] == expected, "Unexpected save/load call order")
    for source in [ROOT / "README.md", DOCS / "contracts.md"]:
        for href in re.findall(r"\]\(([^)]+)\)", source.read_text("utf-8")):
            if "://" not in href and not href.startswith("#"):
                check((source.parent / href.split("#")[0]).is_file(), f"Broken link: {href}")
    return len(types), len(spec)


if __name__ == "__main__":
    try:
        profiles = check_examples()
        types, structural = check_design()
    except (ValueError, KeyError, TypeError, OSError, ET.ParseError, StopIteration) as error:
        sys.exit(f"Design check failed: {error}")
    print(f"OK: {profiles} profiles, negative fixture, {types} types, "
          f"{structural} structural relations, 4 diagrams and local links.")
