"""Show where a recorded reading of an example differs from its hand-written graph.

    python scripts/compare_reading.py clinic
    python scripts/compare_reading.py self   # this repository's AGENTS.md, against docs/self/graph.json

It parses the saved model reply in examples/NAME/recordings/read.json directly,
so it works on a recording made with older reader instructions too, and needs no key.
Rules are matched by their text. Each line names a rule and the fields that differ.
"""

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from rulegate.llm import parse_json  # noqa: E402

FIELDS = ("effect", "governs", "requires", "only_for", "when", "scope")


def hand_scope(scope: str) -> str:
    if scope.startswith("repo:"):
        return "repo"
    return scope[len("path:"):] if scope.startswith("path:") else scope


def normal(rule: dict, hand: bool) -> dict:
    out = {}
    for name in FIELDS:
        value = rule.get(name)
        if name == "scope":
            value = hand_scope(value) if hand else (str(value or "").strip("/") or None)
        elif name in ("when", "effect"):
            value = value or None
        else:
            value = sorted(value or [])
        out[name] = value
    return out


def compare(name: str) -> str:
    example = ROOT / "docs" / "self" if name == "self" else ROOT / "examples" / name
    graph = json.loads((example / "graph.json").read_text())
    saved = json.loads((example / "recordings" / "read.json").read_text())
    read = parse_json(saved["reply"])["rules"]
    by_text = {r["text"].strip(): r for r in read}
    lines = [f"{name}: {saved.get('provider')}/{saved.get('model')}, {len(read)} rules read, "
             f"{sum(r.get('status') != 'retired' for r in graph['rules'])} hand-written"]
    seen = set()
    for rule in graph["rules"]:
        if rule.get("status") == "retired":
            continue
        text = rule["text"].strip()
        got = by_text.get(text) or next((r for t, r in by_text.items() if t.startswith(text) or text.startswith(t)), None)
        if got is None:
            lines.append(f"MISSING  {rule['id']}: {rule['text']}")
            continue
        seen.add(got["text"].strip())
        want, have = normal(rule, True), normal(got, False)
        diffs = [f"{k} {want[k]} -> {have[k]}" for k in FIELDS if want[k] != have[k]]
        if diffs:
            lines.append(f"DIFFERS  {rule['id']}: " + "; ".join(diffs))
    for text, got in by_text.items():
        if text not in seen:
            lines.append(f"EXTRA    {got.get('file')}:{got.get('line')} {got.get('effect')} {got.get('governs')}: {text}")
    return "\n".join(lines)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("name", nargs="*", default=["orchard", "clinic"], help="an example, or self")
    for name in parser.parse_args().name:
        print(compare(name))
