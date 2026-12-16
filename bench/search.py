"""Measure plain-word search on the blind list of action descriptions.

For each description in bench/blind/descriptions-2.json (or a list given with
--list), ask search.kinds_for for
the three best action kinds and see whether the kind the list expects is among
them (docs/dev/plan.md step 3: at least 95% in the top 3).

The list is blind: it was written by someone who never saw the code, and this
script prints only totals, never a description or its expected kind, so a run
does not leak the answers into the work. It reads the list without assuming its
layout: an item is any object with one value naming a known action kind (or a
list of them, any of which counts) and a longer value of plain words.

    python -m bench.search          # three lines of totals
    python -m bench.search --json   # the same as JSON
    python -m bench.search --list examples/search/descriptions.json   # the building list
"""

import hashlib
import json
import sys
from collections.abc import Iterator
from pathlib import Path

from rulegate import meaning, search, store

HERE = Path(__file__).parent
ROOT = HERE.parent
# The newest blind list. descriptions.json was run twice (2026-12-06) and is now kept only for the record;
# descriptions-2.json was written by a writer who saw only the kind ids and meanings.
LIST = HERE / "blind" / "descriptions-2.json"


def vocabularies() -> list[tuple[str, dict]]:
    """(name, rule set) for every vocabulary an item may use, the built-in one first."""
    found = [("built-in", json.loads((ROOT / "src" / "rulegate" / "vocabulary.json").read_text()))]
    for folder in ("examples", "bench/blind"):
        for path in sorted((ROOT / folder).glob("*/graph.json")):
            found.append((path.parent.name, json.loads(path.read_text())))
    return found


def items(data: object, known: set[str], names: set[str],
          context: str | None = None) -> Iterator[tuple[str, set[str], str | None]]:
    """Yield (text, expected kinds, set name or None) from any layout."""
    if isinstance(data, list):
        for value in data:
            yield from items(value, known, names, context)
        return
    if not isinstance(data, dict):
        return
    here = next((v for v in data.values() if isinstance(v, str) and v in names), context)
    expected, texts = set(), []
    for value in data.values():
        values = value if isinstance(value, list) else [value]
        strings = [v for v in values if isinstance(v, str)]
        kinds = [v for v in strings if v in known]
        if kinds and len(kinds) == len(strings):
            expected.update(kinds)
        elif isinstance(value, str) and " " in value.strip():
            texts.append(value)
    if expected and texts:
        yield max(texts, key=len), expected, here
    for value in data.values():
        if isinstance(value, (dict, list)):
            yield from items(value, known, names, here)


def main(argv: list[str] | None = None) -> dict:
    args = sys.argv[1:] if argv is None else argv
    sets = vocabularies()
    known = {kind["id"] for _, data in sets for kind in data.get("kinds", [])}
    names = {name for name, _ in sets}
    stores = {}

    def store_for(name):
        if name not in stores:
            data = dict(sets)[name]
            db = store.connect(":memory:")
            store.load(db, {"kinds": data.get("kinds", []), "resources": data.get("resources", [])})
            stores[name] = db
        return stores[name]

    first = top3 = total = 0
    listed = Path(args[args.index("--list") + 1]) if "--list" in args else LIST
    for text, expected, named in items(json.loads(listed.read_text()), known, names):
        if named is None:
            named = next(name for name, data in sets if expected & {k["id"] for k in data.get("kinds", [])})
        found = [kind for kind, _, _ in search.kinds_for(store_for(named), text, limit=3)]
        total += 1
        first += bool(found) and found[0] in expected
        top3 += bool(expected & set(found))
    rates = {"top3": round(100 * top3 / total, 1) if total else 0.0, "first": round(100 * first / total, 1) if total else 0.0,
             "local_model": meaning.name(), "list": listed.resolve().relative_to(ROOT.resolve()).as_posix() if listed.resolve().is_relative_to(ROOT.resolve()) else str(listed),
             "list_sha256": hashlib.sha256(listed.read_bytes()).hexdigest(), "items": total}
    if "--json" in args:
        print(json.dumps(rates))
    elif not total:
        print("no descriptions could be read from the list")
    else:
        print(f"searched with: full-text, hashed word vectors{', ' + rates['local_model'] if rates['local_model'] else ''}")
        print(f"top 3: {rates['top3']}%")
        print(f"first: {rates['first']}%")
        print(f"95% in the top 3: {'met' if rates['top3'] >= 95 else 'not met'}")
    return rates


if __name__ == "__main__":
    main()
