"""Copy docs/self/vocabulary.json's kinds and resources into docs/self/graph.json.

    python scripts/self_rules.py            # rewrite docs/self/graph.json
    python scripts/self_rules.py OUT.json   # write the merged rule set to OUT.json instead

docs/self/graph.json holds the rules read from this repository's AGENTS.md by hand.
docs/self/vocabulary.json is the vocabulary `rulegate read` reads AGENTS.md with; `rulegate init`
needs the kinds and resources in the rule set too, as the examples' graph.json files have them.
Run this after changing docs/self/vocabulary.json, so that

    rulegate init --rules docs/self/graph.json

loads this repository's own rules. tests/test_reader.py checks the two files agree.
"""

import argparse
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GRAPH = ROOT / "docs" / "self" / "graph.json"

parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
parser.add_argument("out", nargs="?", type=Path, default=GRAPH, help="where to write the merged rule set")
out = parser.parse_args().out

graph = json.loads(GRAPH.read_text())
vocabulary = json.loads((ROOT / "docs" / "self" / "vocabulary.json").read_text())
merged = {key: value for key, value in graph.items() if key not in ("kinds", "resources")}
merged = {"_note": merged.pop("_note"), **vocabulary, **merged} if "_note" in merged else {**vocabulary, **merged}
out.write_text(json.dumps(merged, indent=1, ensure_ascii=False) + "\n")
