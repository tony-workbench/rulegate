"""What if a rule were gone? Decide a list of tool calls with the rule and without it, and say which change.

On a store on disk the whole run is one Relate transaction: the rule is switched off, every call is
decided twice (each in its own session, so the two runs never see each other's history), and then
the transaction is rolled back. The node and relationship counts afterwards must equal those before,
or the run fails. The browser demo has no transactions, so it runs this on a throwaway in-memory copy.
"""

import os
from pathlib import Path

from .queries import Db

COUNTS = "MATCH (n) WITH count(n) AS nodes OPTIONAL MATCH ()-[e]->() RETURN nodes, count(e) AS relationships"
KNOWN = "MATCH (r:Rule) WHERE r.id IN $ids RETURN collect(r.id) AS ids"
SWITCH_OFF = "MATCH (r:Rule) WHERE r.id IN $ids SET r.status = 'retired'"


class WhatIfError(Exception):
    """A rule id that is not in the store, or a store that cannot be rolled back."""


def counts(db: Db) -> tuple[int, int]:
    row = dict(db.execute(COUNTS).single())
    return row["nodes"], row["relationships"]


def make_repo(scenarios: dict, root: Path | str) -> None:
    """The files and folders the calls expect, as empty files under `root`."""
    for name in scenarios.get("files", []) + scenarios.get("tools", []):
        path = Path(root) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    for name in scenarios.get("folders", []):
        (Path(root) / name).mkdir(parents=True, exist_ok=True)


def call_for(step: dict, root: Path | str) -> dict:
    cwd = os.path.join(str(root), step.get("cwd", "")).rstrip("/") or str(root)
    if step["tool"] == "Bash":
        return {"tool_name": "Bash", "tool_input": {"command": step["command"]}, "cwd": cwd}
    path = step["path"] if step["path"].startswith(("/", "~")) else os.path.join(str(root), step["path"])
    return {"tool_name": step["tool"], "tool_input": {"file_path": path}, "cwd": cwd}


def decide_all(db: Db, scenarios: dict, root: Path | str, tag: str) -> list[dict]:
    """Every step of every session, decided in order; each session runs as `tag:name`."""
    from . import cli  # here, so the browser build can import this module before the package is complete

    out = []
    for session in scenarios["sessions"]:
        for number, step in enumerate(session["steps"]):
            worst, verdicts = cli.simulate(db, call_for(step, root), str(root), f"{tag}:{session['name']}")
            out.append({"session": session["name"], "step": number,
                        "text": step.get("command") or f"{step['tool']} {step['path']}",
                        "decision": worst, "rules": sorted({r["id"] for v in verdicts for r in v.decisive})})
    return out


def run(db: Db, scenarios: dict, without: list[str], root: Path | str, throwaway: bool = False) -> dict:
    """Decide `scenarios` with every rule, then without the rules in `without`, and undo it all.

    Returns {without, steps, changed: [{session, step, text, before, after, rules_before}], counts, undo}.
    `throwaway` says the store is a copy made for this run (the browser), so it is not rolled back.
    """
    without = list(dict.fromkeys(without))
    found = set(db.execute(KNOWN, {"ids": without}).single()["ids"])
    missing = [rule for rule in without if rule not in found]
    if missing:
        raise WhatIfError(f"no rule named {', '.join(missing)}")
    transaction = hasattr(db, "rollback") and hasattr(db, "autocommit") and not throwaway
    if not transaction and not throwaway:
        raise WhatIfError("this store cannot roll back; run the what-if on a copy")
    before = counts(db)
    make_repo(scenarios, root)
    if transaction:
        db.autocommit = False
    try:
        with_rule = decide_all(db, scenarios, root, "whatif-with")
        db.execute(SWITCH_OFF, {"ids": without})
        without_rule = decide_all(db, scenarios, root, "whatif-without")
    finally:
        if transaction:
            db.rollback()
            db.autocommit = True
    after = counts(db) if transaction else before
    if after != before:
        raise WhatIfError(f"the store held {before[0]} nodes and {before[1]} relationships before, {after[0]} and {after[1]} after")
    changed = [{"session": a["session"], "step": a["step"], "text": a["text"], "before": a["decision"],
                "after": b["decision"], "rules_before": a["rules"]}
               for a, b in zip(with_rule, without_rule) if a["decision"] != b["decision"]]
    return {"without": without, "steps": len(with_rule), "changed": changed,
            "counts": {"nodes": before[0], "relationships": before[1]},
            "undo": "rolled back" if transaction else "thrown away"}
