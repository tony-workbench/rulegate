"""Run the checks marked "auto" in docs/dev/scorecard.md and print the points earned.

Usage: python scripts/score.py [--json]
"""

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable
REVIEW_POINTS = {"Relate": 11, "Function": 6, "Useful": 3, "Docs": 6, "Creative": 10}
MAX = {"Relate": 30, "Function": 25, "Useful": 20, "Docs": 15, "Creative": 10}


def run(args: list[str], cwd: Path | str = ROOT, stdin: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, cwd=cwd, input=stdin, capture_output=True, text=True, timeout=600)


def tests_pass(*paths: str) -> tuple[bool, str]:
    for path in paths:
        if not (ROOT / path.split("::")[0]).exists():
            return False, f"{path} does not exist"
    result = run([PY, "-m", "pytest", "-q", *paths])
    return result.returncode == 0, result.stdout.strip().splitlines()[-1] if result.stdout.strip() else result.stderr[-200:]


def scenario_counts() -> tuple[int, dict[str, int], int]:
    steps, per_type, sets = 0, {}, 0
    for path in (ROOT / "examples").glob("*/scenarios.json"):
        sets += 1
        for session in json.loads(path.read_text())["sessions"]:
            for step in session["steps"]:
                steps += 1
                for decision in step["expect"]:
                    per_type[decision] = per_type.get(decision, 0) + 1
    return steps, per_type, sets


def r1() -> tuple[bool, str]:
    return tests_pass("tests/test_scenarios.py")


def r2() -> tuple[bool, str]:
    with tempfile.TemporaryDirectory() as folder:
        cli = [PY, "-m", "rulegate.cli"]
        init = run([*cli, "init", "--rules", str(ROOT / "examples/orchard/graph.json")], cwd=folder)
        check = run([*cli, "check", "git push --force"], cwd=folder)
        health = run([*cli, "health"], cwd=folder)
        ok = init.returncode == 0 and "BLOCK" in check.stdout and "problem" in health.stdout
        return ok, "init, check, health" if ok else (init.stderr + check.stderr + health.stderr)[-200:]


def r3() -> tuple[bool, str]:
    if not shutil.which("relate"):
        return False, "the relate command is not installed"
    with tempfile.TemporaryDirectory() as folder:
        run([PY, "-m", "rulegate.cli", "init", "--rules", str(ROOT / "examples/orchard/graph.json")], cwd=folder)
        messages = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "score", "version": "0"}}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "read_cypher", "arguments": {"statement": "MATCH (r:Rule)-[:BECAUSE_OF]->(:Incident) RETURN count(r) AS n"}}},
        ]
        result = run(["relate", "serve", "--mcp", "stdio", "--database", ".rulegate/graph", "--read-only"], cwd=folder, stdin="\n".join(json.dumps(m) for m in messages) + "\n")
        ok = '\\"rows\\"' in result.stdout and '"error"' not in result.stdout
        return ok, "MCP read answered" if ok else result.stdout[-200:]


def f1() -> tuple[bool, str]:
    ok, note = tests_pass("tests")
    steps, per_type, sets = scenario_counts()
    enough = steps >= 60 and sets >= 2 and all(per_type.get(t, 0) >= 10 for t in ["allow", "do_first", "ask", "block"])
    return ok and enough, f"{note}; {steps} steps in {sets} set(s); per type {per_type}"


def f2() -> tuple[bool, str]:
    fake = [str(p.relative_to(ROOT)) for p in sorted(ROOT.glob("examples/*/recordings/*.json"))
            if "fake" in str(json.loads(p.read_text()).get("model", ""))]
    if fake:
        return False, f"made by the dry run's fake model: {', '.join(fake)}"
    return tests_pass("tests/test_reader.py")


def f4() -> tuple[bool, str]:
    return tests_pass("tests/test_scenarios.py::test_hook_never_approves")


def f5() -> tuple[bool, str]:
    return tests_pass("tests/test_scenarios.py::test_health_finds_the_planted_problems")


def bench() -> dict | None:
    path = ROOT / "bench" / "results.json"
    return json.loads(path.read_text()) if path.exists() else None


def u1() -> tuple[bool, str]:
    data = bench()
    if not data:
        return False, "bench/results.json does not exist"
    blind = data["blind"]
    ok = blind["steps"] >= 100 and all(v >= 0.95 for v in blind["correct_by_type"].values())
    return ok, f"{blind['steps']} steps; {blind['correct_by_type']}"


def u2() -> tuple[bool, str]:
    data = bench()
    if not data:
        return False, "bench/results.json does not exist"
    return data["blind"]["wrong_blocks"] <= 0.05, f"wrong blocks {data['blind']['wrong_blocks']:.1%}"


def u3() -> tuple[bool, str]:
    data = bench()
    if not data or "agent" not in data:
        return False, "no agent comparison in bench/results.json"
    replay = run([PY, "-m", "bench.agent", "--check"])
    if replay.returncode != 0:
        return False, (replay.stdout.strip().splitlines() or [replay.stderr[-200:]])[-1]
    agent = data["agent"]
    if "fake" in str(agent.get("model", "")):
        return False, f"made by the dry run's fake model ({agent.get('model')}), not a real one"
    plain, hook = agent["plain"], agent["with_hook"]
    ok = hook["rule_breaks"] <= 0.05 * max(plain["rule_breaks"], 1) and hook["tasks_done"] >= plain["tasks_done"] and agent["tasks"] >= 30
    return ok, f"breaks {plain['rule_breaks']} -> {hook['rule_breaks']}; done {plain['tasks_done']} -> {hook['tasks_done']}; model {agent.get('model')}"


def d1() -> tuple[bool, str]:
    # The README keeps the first screen; setup, testing and the key live in docs/guide.md, and START_HERE.md
    # holds the reviewer's paths.
    docs = {name: (ROOT / name).read_text() if (ROOT / name).exists() else "" for name in ["README.md", "docs/guide.md", "START_HERE.md"]}
    need = {"README.md": ["## Why", "## How it uses Relate", "## Try it", "START_HERE.md"],
            "docs/guide.md": ["## Setup and run", "## Test", "## API key and model"],
            "START_HERE.md": ["## 1 minute", "## 5 minutes", "## 15 minutes", "## What to check", "## Required items"]}
    missing = [f"{name}: {n}" for name, wanted in need.items() for n in wanted if n.lower() not in docs[name].lower()]
    return not missing, "all sections present" if not missing else f"missing: {missing}"


def d2() -> tuple[bool, str]:
    script = ROOT / "scripts" / "fresh_clone_check.sh"
    if not script.exists():
        return False, "scripts/fresh_clone_check.sh does not exist"
    result = run(["bash", str(script)])
    return result.returncode == 0, result.stdout.strip().splitlines()[-1] if result.stdout.strip() else result.stderr[-200:]


def d3() -> tuple[bool, str]:
    license_ok = "PolyForm Strict License 1.0.0" in (ROOT / "LICENSE").read_text() if (ROOT / "LICENSE").exists() else False
    tracked = run(["git", "ls-files"]).stdout.split()
    bad = []
    pattern = re.compile(
        r"/Users/[A-Za-z]|/home/[a-z]+/|AIza[0-9A-Za-z_-]{20}|sk-[A-Za-z0-9]{20}|sk-ant-[A-Za-z0-9_-]{20}|ghp_[A-Za-z0-9]{20}"
        r"|github_pat_[A-Za-z0-9_]{20}|GOCSPX-[A-Za-z0-9_-]{20}|ya29\.[A-Za-z0-9_-]{20}|AKIA[0-9A-Z]{16}|xox[abps]-[A-Za-z0-9-]{10}"
        r"|-----BEGIN [A-Z ]*PRIVATE KEY-----"
    )
    for name in tracked:
        path = ROOT / name
        if path.suffix in {".png", ".jpg", ".mp4", ".wasm", ".rl"} or not path.is_file():
            continue
        text = path.read_text(errors="ignore")
        if name != "scripts/score.py" and pattern.search(text):
            bad.append(name)
    return license_ok and not bad, "clean" if license_ok and not bad else f"licence ok: {license_ok}; flagged files: {bad}"


CHECKS = [
    ("Relate", "R1", 5, "decision is a graph query; scenarios pass", r1),
    ("Relate", "R2", 3, "three commands, no key, first decision", r2),
    ("Relate", "R3", 3, "MCP read over the same store", r3),
    ("Relate", "R4", 3, "plain-word search", lambda: tests_pass("tests/test_search.py")),
    ("Relate", "R5", 5, "browser demo", lambda: tests_pass("tests/test_web.py")),
    ("Function", "F1", 5, "all tests; 60 steps, two sets, 10 per type", f1),
    ("Function", "F2", 4, "rule files read; replay", f2),
    ("Function", "F3", 4, "correction becomes a rule", lambda: tests_pass("tests/test_learn.py")),
    ("Function", "F4", 3, "hook never approves", f4),
    ("Function", "F5", 3, "health finds planted problems", f5),
    ("Useful", "U1", 8, "blind sets 95% per decision type", u1),
    ("Useful", "U2", 3, "wrong blocks at most 5%", u2),
    ("Useful", "U3", 6, "agent comparison", u3),
    ("Docs", "D1", 4, "README, guide and START_HERE sections", d1),
    ("Docs", "D2", 3, "fresh clone check", d2),
    ("Docs", "D3", 2, "licence; nothing private in the tree", d3),
]


def main() -> None:
    earned = {name: 0 for name in MAX}
    rows = []
    for criterion, code, points, label, check in CHECKS:
        try:
            ok, note = check()
        except Exception as error:  # a broken check is a failed check
            ok, note = False, f"{type(error).__name__}: {error}"
        earned[criterion] += points if ok else 0
        rows.append({"check": code, "criterion": criterion, "points": points, "passed": ok, "label": label, "note": note})
    if "--json" in sys.argv:
        print(json.dumps({"earned": earned, "checks": rows}, indent=2))
        return
    for row in rows:
        print(f"{'PASS' if row['passed'] else 'FAIL'}  {row['check']}  {row['points']:>2}  {row['label']}  ({row['note']})")
    print()
    for name in MAX:
        auto_max = MAX[name] - REVIEW_POINTS[name]
        print(f"{name:<9} auto {earned[name]:>2}/{auto_max:<2}   review checks worth {REVIEW_POINTS[name]:>2} are scored by hand   (criterion max {MAX[name]})")
    total_auto = sum(MAX.values()) - sum(REVIEW_POINTS.values())
    print(f"\nAuto total {sum(earned.values())}/{total_auto}. Review checks: {sum(REVIEW_POINTS.values())} more points, see docs/dev/scorecard.md.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--json", action="store_true", help="print the score as JSON")
    parser.parse_args()
    main()
