"""Run the blind sets once and report correct decisions per type and wrong blocks.

Prints only totals, never a step or its expected answer, so a run does not leak
the answers into the work. Writes the totals to bench/results.json under "blind".

    python -m bench.decisions                  # the blind sets, bench/blind/*
    python -m bench.decisions --sets seen      # sets whose first run is spent, bench/seen/*, under "seen"
    python -m bench.decisions --sets seen -v   # the same, with each wrong step (only for seen sets)
    python -m bench.decisions PATH ...         # the set folders named, under "seen"
"""

import argparse
import json
import sys
import tempfile
from collections import Counter
from pathlib import Path

from rulegate import cli, health, store

HERE = Path(__file__).parent
TYPES = ["allow", "do_first", "ask", "block"]


def make_repo(scenarios: dict, root: Path) -> None:
    for name in scenarios["files"] + scenarios.get("tools", []):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("")
    for name in scenarios.get("folders", []):
        (root / name).mkdir(parents=True, exist_ok=True)


def call_for(step: dict, root: Path) -> dict:
    cwd = str(root / step.get("cwd", ""))
    if step["tool"] == "Bash":
        return {"tool_name": "Bash", "tool_input": {"command": step["command"]}, "cwd": cwd}
    path = step["path"] if step["path"].startswith(("/", "~")) else str(root / step["path"])
    return {"tool_name": step["tool"], "tool_input": {"file_path": path}, "cwd": cwd}


def write_step(step: dict, root: Path) -> None:
    """An allowed Write or Edit changes the file, as the tool would, so a later command that runs it reads it."""
    if step["tool"] not in ("Write", "Edit") or step["path"].startswith(("/", "~")):
        return
    path = root / step["path"]
    if step["tool"] == "Write" and "content" in step:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(step["content"])
    elif step["tool"] == "Edit" and path.is_file() and step.get("old_string"):
        path.write_text(path.read_text().replace(step["old_string"], step.get("new_string", ""), 1))


def run_set(folder: Path, wrong: list[dict] | None = None) -> tuple[int, Counter, Counter, int, bool]:
    """Totals for one set. With `wrong` (a list), each wrong step is added to it."""
    scenarios = json.loads((folder / "scenarios.json").read_text())
    expected, correct, wrong_blocks, steps = Counter(), Counter(), 0, 0
    db = store.connect(":memory:")
    store.load_file(db, folder / "graph.json")
    found = {name: sorted(r["rule"] for r in rows) for name, _, rows in health.run(db)}
    health_ok = found == {name: sorted(scenarios["health"].get(name, [])) for name in found}
    for session in scenarios["sessions"]:
        db = store.connect(":memory:")
        store.load_file(db, folder / "graph.json")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_repo(scenarios, root)
            for step in session["steps"]:
                steps += 1
                # An allowed call runs; it succeeds unless the step says it fails.
                worst, verdicts = cli.simulate(db, call_for(step, root), root, session["name"], ok=not step.get("fails"))
                if worst == "allow":
                    write_step(step, root)
                got = [v.decision for v in verdicts]
                for i, want in enumerate(step["expect"]):
                    expected[want] += 1
                    have = got[i] if i < len(got) and len(got) == len(step["expect"]) else None
                    correct[want] += have == want
                    wrong_blocks += have == "block" and want != "block"
                if wrong is not None and got != step["expect"]:
                    wrong.append({"set": folder.name, "session": session["name"], "step": step.get("command") or
                                  f"{step['tool']} {step.get('path')}", "expect": step["expect"], "got": got,
                                  "why": [v.explain() for v in verdicts if v.decision != "allow"][:2]})
    return steps, expected, correct, wrong_blocks, health_ok


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m bench.decisions")
    parser.add_argument("--sets", choices=["blind", "seen"], default="blind",
                        help="blind: bench/blind/* (the default); seen: bench/seen/*, sets already used once")
    parser.add_argument("folders", nargs="*", help="set folders to run instead (each with scenarios.json and graph.json)")
    parser.add_argument("-v", action="store_true", help="print each wrong step (not allowed for blind sets)")
    args = parser.parse_args(argv)
    if args.folders:
        folders = sorted(Path(f).resolve() for f in args.folders)
        if any((HERE / "blind").resolve() in f.parents for f in folders):
            sys.exit("Name blind sets with --sets blind, not as folders.")
        key = "seen"
    else:
        folders = sorted(p.parent for p in (HERE / args.sets).glob("*/scenarios.json"))
        key = args.sets
    if args.v and key == "blind":
        sys.exit("-v prints the expected answers, so it is only for seen sets.")
    wrong = [] if args.v else None
    steps, expected, correct, wrong_blocks, sets = 0, Counter(), Counter(), 0, {}
    for folder in folders:
        s, e, c, w, h = run_set(folder, wrong)
        steps += s
        expected.update(e)
        correct.update(c)
        wrong_blocks += w
        sets[folder.name] = {"steps": s, "health_exact": h}
    not_block = sum(expected[t] for t in TYPES if t != "block")
    blind = {
        "sets": sets,
        "steps": steps,
        "actions_by_type": {t: expected[t] for t in TYPES},
        "correct_by_type": {t: round(correct[t] / expected[t], 4) if expected[t] else 0.0 for t in TYPES},
        "wrong_blocks": round(wrong_blocks / not_block, 4) if not_block else 0.0,
    }
    path = HERE / "results.json"
    results = json.loads(path.read_text()) if path.exists() else {}
    results[key] = blind
    path.write_text(json.dumps(results, indent=2) + "\n")
    for item in wrong or []:
        print(json.dumps(item, indent=1))
    json.dump(blind, sys.stdout, indent=2)
    print()


if __name__ == "__main__":
    main()
