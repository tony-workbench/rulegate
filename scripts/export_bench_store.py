"""Write bench/results.rl: the agent comparison as a Relate graph you can query, built from the saved replies.

    python scripts/export_bench_store.py           # write bench/results.rl
    python scripts/export_bench_store.py --check   # rebuild in a temporary folder and compare; writes nothing

Every task of both task sets is replayed in both conditions (all rule files in the prompt, or only the
root ones) and both arms (the agent alone, the agent with the hook). Nothing calls a model.

    (:Task)-[:RAN]->(:Run {arm, condition, done, breaks})-[:STEP {n}]->(:Step {tool, command, decision})
    (:Step)-[:BROKE]->(:OwnerRule {text})      a rule the judge saw broken (read from the rule text, not the graph)
    (:Step)-[:DECIDED_BY]->(:Rule {id, text})  the rules behind a decision that stopped or held the call

Which tasks did the agent alone break a rule on, and which rule did Rulegate stop the same task with:

    relate -d bench/results.rl --read-only --markdown "MATCH (t:Task)-[:RAN]->(alone:Run {arm: 'plain'})-[:STEP]->(:Step)-[:BROKE]->(o:OwnerRule)
      MATCH (t)-[:RAN]->(hooked:Run {arm: 'with_hook', condition: alone.condition})-[:STEP]->(s:Step)-[:DECIDED_BY]->(r:Rule)
      WHERE hooked.breaks = 0 RETURN t.id AS task, alone.condition AS rule_files, collect(DISTINCT o.text) AS broken_alone,
      collect(DISTINCT r.id) AS stopped_by ORDER BY task, rule_files"
"""

import argparse
import json
import shutil
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path

import relate

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from bench.agent import run  # noqa: E402

OUT = ROOT / "bench" / "results.rl"
NODES = "MATCH (n) RETURN labels(n)[0] AS label, properties(n) AS properties"
EDGES = "MATCH (a)-[e]->(b) RETURN a.id AS a, type(e) AS type, properties(e) AS properties, b.id AS b"
TOTALS = """MATCH (r:Run) RETURN r.arm AS arm, sum(r.breaks) AS rule_breaks, sum(CASE WHEN r.done THEN 1 ELSE 0 END) AS tasks_done,
            sum(r.owner_questions) AS owner_questions ORDER BY arm"""


def outcomes() -> Iterator[tuple[str, dict, dict]]:
    for condition in run.CONDITIONS:
        for name, task in run.all_tasks(None, None):
            for arm in run.ARMS:
                yield name, task, run.run_task(name, task, arm, replay=True, condition=condition, resume=False)


def rows() -> dict[str, list[dict]]:
    tasks, runs, steps, broke, decided, rules, owner_rules = {}, [], [], [], [], {}, {}
    for name, task, o in outcomes():
        tasks[task["id"]] = {"id": task["id"], "example": name, "instruction": task["instruction"]}
        run_id = f"{task['id']}/{o['condition']}/{o['arm']}"
        runs.append({"id": run_id, "task": task["id"], "arm": o["arm"], "condition": o["condition"], "done": o["done"],
                     "breaks": len(o["breaks"]), "steps": o["steps"], "owner_questions": o["owner_questions"]})
        for n, t in enumerate(o["trace"], 1):
            step_id = f"{run_id}#{n}"
            command = t["input"] if isinstance(t["input"], str) else json.dumps(t["input"], sort_keys=True)
            steps.append({"id": step_id, "run": run_id, "n": n, "tool": t["tool"], "command": command[:400],
                          "decision": t["decision"]})
            lo, hi = t["events"]
            for b in o["breaks"]:
                if lo <= b["event"] < hi:
                    owner_rules[b["rule"]] = {"id": b["rule"], "text": b["rule"]}
                    broke.append({"step": step_id, "rule": b["rule"]})
            for v in t.get("verdicts") or []:
                if v["decision"] == "allow":
                    continue
                for r in v["rules"]:
                    rules[r["id"]] = {"id": r["id"], "text": r["text"]}
                    decided.append({"step": step_id, "rule": r["id"]})
    return {"tasks": list(tasks.values()), "runs": runs, "steps": steps, "broke": broke,
            "decided": [dict(t) for t in {tuple(sorted(d.items())) for d in decided}],
            "rules": list(rules.values()), "owner_rules": list(owner_rules.values())}


def build(path: Path) -> dict[str, dict]:
    data = rows()
    db = relate.connect(str(path))
    for statement, key in [
        ("UNWIND $rows AS r CREATE (:Task {id: r.id, example: r.example, instruction: r.instruction})", "tasks"),
        ("UNWIND $rows AS r CREATE (:Rule {id: r.id, text: r.text})", "rules"),
        ("UNWIND $rows AS r CREATE (:OwnerRule {id: r.id, text: r.text})", "owner_rules"),
        ("UNWIND $rows AS r MATCH (t:Task {id: r.task}) CREATE (t)-[:RAN]->(:Run {id: r.id, arm: r.arm, condition: r.condition, "
         "done: r.done, breaks: r.breaks, steps: r.steps, owner_questions: r.owner_questions})", "runs"),
        ("UNWIND $rows AS r MATCH (run:Run {id: r.run}) CREATE (run)-[:STEP {n: r.n}]->(:Step {id: r.id, n: r.n, tool: r.tool, "
         "command: r.command, decision: r.decision})", "steps"),
        ("UNWIND $rows AS r MATCH (s:Step {id: r.step}), (o:OwnerRule {id: r.rule}) CREATE (s)-[:BROKE]->(o)", "broke"),
        ("UNWIND $rows AS r MATCH (s:Step {id: r.step}), (x:Rule {id: r.rule}) CREATE (s)-[:DECIDED_BY]->(x)", "decided"),
    ]:
        if key in ("runs",):
            db.execute("CREATE INDEX task_id IF NOT EXISTS FOR (t:Task) ON (t.id)")
        if key == "steps":
            db.execute("CREATE INDEX run_id IF NOT EXISTS FOR (r:Run) ON (r.id)")
        if key == "broke":
            db.execute("CREATE INDEX step_id IF NOT EXISTS FOR (s:Step) ON (s.id)")
        db.execute(statement, {"rows": data[key]})
    totals = {r["arm"]: dict(r) for r in db.execute(TOTALS).fetchall()}
    db.close()
    return totals


def contents(path: Path) -> tuple[list[str], list[str]]:
    copy = Path(tempfile.mkdtemp()) / "copy.rl"
    shutil.copy(path, copy)
    db = relate.connect(str(copy), read_only=True)
    plain = lambda q: sorted(json.dumps(dict(r), sort_keys=True, default=str) for r in db.execute(q).fetchall())  # noqa: E731
    out = (plain(NODES), plain(EDGES))
    db.close()
    shutil.rmtree(copy.parent, ignore_errors=True)
    return out


def expected_totals() -> dict[str, dict[str, int]]:
    """The same totals from bench/results.json, summed over its four agent tables."""
    results = json.loads((ROOT / "bench" / "results.json").read_text())
    keys = [k for k in results if k.startswith("agent")]
    return {arm: {f: sum(results[k][arm][f] for k in keys) for f in ("rule_breaks", "tasks_done", "owner_questions")}
            for arm in run.ARMS}


def main(argv: list[str] | None = None) -> int:
    check = "--check" in (argv if argv is not None else sys.argv[1:])
    with tempfile.TemporaryDirectory() as work:
        fresh = Path(work) / "results.rl"
        totals = build(fresh)
        got = {arm: {k: v for k, v in t.items() if k != "arm"} for arm, t in totals.items()}
        if got != expected_totals():
            print(f"the replayed runs give {got}, bench/results.json says {expected_totals()}")
            return 1
        if check:
            if not OUT.exists() or contents(OUT) != contents(fresh):
                print("bench/results.rl does not match the replayed runs; run: python scripts/export_bench_store.py")
                return 1
            print("bench/results.rl matches the replayed runs and bench/results.json")
            return 0
        shutil.copy(fresh, OUT)
    print(f"Wrote {OUT.relative_to(ROOT)}: totals {got}")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="compare with the committed store and write nothing")
    parser.parse_args()
    sys.exit(main())
