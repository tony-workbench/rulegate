"""A second answer to "which rules reach this action?", written in plain Python with no Cypher.

    python scripts/oracle.py

It replays every scenario step of the example and development rule sets through Rulegate, and for
each walk the gate runs (`queries/gate/applicable.cypher`) it works out the same answer by itself,
straight from the rule set's graph.json: up the kind tree, up the scope tree, down into folders
inside a deleted one, then the ONLY_FOR and ONLY_TO filters. It shares no code with the gate: it
reads only the JSON file and the walk's parameters. The two must agree on every walk, rule by rule,
including how many hops each walk took. Exit code 1 if they ever differ.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from rulegate.queries import Db
    from rulegate.queries import Result

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

# The rule sets to replay: the two examples and the development sets (never a fresh blind set).
SETS = sorted(p.parent for p in [*ROOT.glob("examples/*/scenarios.json"), *ROOT.glob("bench/seen/*/scenarios.json")])
MAX_HOPS = 20


def as_list(value: list[str] | None) -> list[str]:
    return [] if value is None else [value] if isinstance(value, str) else list(value)


class Oracle:
    """The rule set as plain dictionaries, and the walk done by hand."""

    def __init__(self, data: dict[str, list[dict]]) -> None:
        self.kind_parent = {k["id"]: k.get("parent") for k in data.get("kinds", [])}
        self.scope_parent = {s["id"]: s.get("parent") for s in data.get("scopes", [])}
        self.scope_path = {s["id"]: s.get("path") for s in data.get("scopes", [])}
        self.rules = [r for r in data.get("rules", []) if r.get("status", "active") == "active"]

    @staticmethod
    def up(start: str, parent: dict[str, str | None]) -> dict[str, int]:
        """{node: hops} for the node and everything above it, at most MAX_HOPS up."""
        found, node, hops = {}, start, 0
        while node is not None and hops <= MAX_HOPS and node not in found:
            found[node] = hops
            node, hops = parent.get(node), hops + 1
        return found

    @staticmethod
    def matches(place: str, glob: str) -> bool:
        """A place pattern matched whole: * is any text, ? one character, everything else itself."""
        regex = "".join(".*" if c == "*" else "." if c == "?" else re.escape(c) for c in glob)
        return re.fullmatch(regex, place, re.S) is not None

    def applicable(self, p: dict) -> dict[str, tuple[int, int | None]]:
        """{rule id: (kind hops, scope hops or None)} for the walk with parameters `p`."""
        known = set(self.kind_parent) | {v for v in self.kind_parent.values() if v}
        kinds = self.up(p["kind"], self.kind_parent) if p["kind"] in known else {}
        scopes = self.up(p["scope"], self.scope_parent) if p["scope"] in self.scope_parent else {}
        out = {}
        for rule in self.rules:
            kind_hops = [kinds[k] for k in as_list(rule.get("governs")) if k in kinds]
            if not kind_hops:
                continue
            scope = rule.get("scope")
            path = self.scope_path.get(scope)
            inside = (bool(p["subtree"]) and path is not None and not path.startswith("/")
                      and (p["target"] == "" or path == p["target"] or path.startswith(p["target"] + "/")))
            if scope not in scopes and not inside:
                continue
            only_for = as_list(rule.get("only_for"))
            pool = p["all_resources"] if rule["effect"] == "allow" else p["resources"]
            if only_for and not any(r in pool for r in only_for):
                continue
            only_to = as_list(rule.get("only_to"))
            places = list(p.get("destinations") or [])
            if only_to:
                hit = [any(self.matches(place, g) for g in only_to) for place in places]
                if rule["effect"] == "allow" and not (places and all(hit)):
                    continue
                if rule["effect"] != "allow" and places and not any(hit):
                    continue
            # The gate's kind walk ends on the GOVERNS edge, so its length is the KIND_OF hops plus one.
            out[rule["id"]] = (min(kind_hops) + 1, scopes.get(scope))
        return out


class Watch:
    """The store, with every run of the applicable walk written down."""

    def __init__(self, db: Db, statement: str) -> None:
        self.db, self.statement, self.walks = db, statement, []

    def execute(self, statement: str, params: dict | None = None) -> Result:
        rows = self.db.execute(statement, params) if params is not None else self.db.execute(statement)
        if statement == self.statement:
            rows = [dict(r) for r in rows]
            self.walks.append((dict(params), rows))
            return Rows(rows)
        return rows

    def __getattr__(self, name):
        return getattr(self.db, name)


class Rows(list):
    def single(self) -> dict | None:
        return self[0] if self else None


def call_for(step: dict, root: Path | str) -> dict:
    cwd = str(Path(root) / step.get("cwd", ""))
    if step["tool"] == "Bash":
        return {"tool_name": "Bash", "tool_input": {"command": step["command"]}, "cwd": cwd}
    path = step["path"] if step["path"].startswith(("/", "~")) else str(Path(root) / step["path"])
    return {"tool_name": step["tool"], "tool_input": {"file_path": path}, "cwd": cwd}


def replay(folder: Path) -> tuple[int, int, list[dict]]:
    """(steps, walks, differences) for one rule set."""
    from rulegate import cli, gate, store

    data = json.loads((folder / "graph.json").read_text())
    scenarios = json.loads((folder / "scenarios.json").read_text())
    oracle = Oracle(data)
    db = store.connect(":memory:")
    store.load(db, data)
    watch = Watch(db, gate.APPLICABLE)
    steps, differences = 0, []
    with tempfile.TemporaryDirectory() as work:
        root = Path(work)
        for name in scenarios.get("files", []) + scenarios.get("tools", []):
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text("")
        for name in scenarios.get("folders", []):
            (root / name).mkdir(parents=True, exist_ok=True)
        for session in scenarios["sessions"]:
            for step in session["steps"]:
                steps += 1
                cli.simulate(watch, call_for(step, root), root, session["name"])
    for params, rows in watch.walks:
        graph = {r["id"]: (r["kind_dist"], None if r["inner"] else r["scope_dist"]) for r in rows}
        plain = oracle.applicable(params)
        if graph != plain:
            differences.append({"kind": params["kind"], "target": params["target"], "scope": params["scope"],
                                "graph": graph, "oracle": plain})
    return steps, len(watch.walks), differences


def main() -> int:
    total_steps = total_walks = 0
    failed = False
    for folder in SETS:
        steps, walks, differences = replay(folder)
        total_steps += steps
        total_walks += walks
        name = folder.relative_to(ROOT).as_posix()
        print(f"{name}: {walks} walks over {steps} steps, {walks - len(differences)} identical")
        for d in differences[:5]:
            failed = True
            print(f"  differs: {d['kind']} {d['target']!r} in {d['scope']}\n    graph:  {d['graph']}\n    oracle: {d['oracle']}")
        failed |= bool(differences)
    if total_walks == 0:
        # No walk was seen (the statement the gate runs changed): agreeing on nothing proves nothing.
        print("No applicable walk was recorded, so nothing was compared.")
        failed = True
    print(("The oracle and the graph DISAGREE." if failed else
           f"The oracle and the graph agree on all {total_walks} walks ({total_steps} steps, {len(SETS)} rule sets)."))
    return 1 if failed else 0


if __name__ == "__main__":
    argparse.ArgumentParser(description=__doc__.splitlines()[0]).parse_args()
    sys.exit(main())
