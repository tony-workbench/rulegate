"""`rulegate whatif` (a rule switched off inside a transaction that is rolled back), `check --show-cypher`,
`health --rules / --sarif / --strict`, and the plain-Python oracle."""

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

from rulegate import store, whatif

ROOT = Path(__file__).resolve().parent.parent
ORCHARD = ROOT / "examples" / "orchard"


def rulegate(*args, cwd):
    return subprocess.run([sys.executable, "-m", "rulegate.cli", *args], cwd=cwd, capture_output=True, text=True)


@pytest.fixture
def project(tmp_path):
    assert rulegate("init", "--rules", str(ORCHARD / "graph.json"), cwd=tmp_path).returncode == 0
    return tmp_path


def test_whatif_lists_the_calls_that_change_and_rolls_everything_back(project):
    done = rulegate("whatif", "--without", "backup-before-delete", "--steps", str(ORCHARD / "scenarios.json"), cwd=project)
    assert done.returncode == 0, done.stderr
    lines = done.stdout.splitlines()
    assert lines[0] == "Without backup-before-delete, 7 of 60 tool calls are decided differently:"
    assert any("rm src/app.py" in line and line.endswith("DO FIRST -> ALLOW") for line in lines)
    assert lines[-1] == "Rolled back: the store holds 60 nodes and 104 relationships, as before."
    # Nothing of the two runs stays: no session history, and the rule is active again.
    assert rulegate("log", cwd=project).stdout == ""
    again = rulegate("check", "rm src/app.py", cwd=project)
    assert again.returncode == 2 and again.stdout.startswith("DO FIRST")


def test_whatif_refuses_a_rule_that_is_not_there(project):
    done = rulegate("whatif", "--without", "no-such-rule", "--steps", str(ORCHARD / "scenarios.json"), cwd=project)
    assert done.returncode == 1 and "no rule named no-such-rule" in done.stderr


def test_whatif_needs_a_store_that_can_roll_back_or_a_throwaway_copy(tmp_path):
    db = store.connect(":memory:")
    store.load_file(db, ORCHARD / "graph.json")
    scenarios = json.loads((ORCHARD / "scenarios.json").read_text())

    class NoTransactions:
        def execute(self, statement, params=None):
            return db.execute(statement, params) if params is not None else db.execute(statement)

    with pytest.raises(whatif.WhatIfError, match="cannot roll back"):
        whatif.run(NoTransactions(), scenarios, ["backup-before-delete"], tmp_path)
    result = whatif.run(NoTransactions(), scenarios, ["backup-before-delete"], tmp_path, throwaway=True)
    assert result["undo"] == "thrown away" and len(result["changed"]) == 7


def test_whatif_in_memory_rolls_back_too(tmp_path):
    db = store.connect(":memory:")
    store.load_file(db, ORCHARD / "graph.json")
    before = whatif.counts(db)
    result = whatif.run(db, json.loads((ORCHARD / "scenarios.json").read_text()), ["never-read-secrets"], tmp_path)
    assert result["undo"] == "rolled back" and whatif.counts(db) == before
    assert {c["after"] for c in result["changed"]} <= {"allow", "ask", "do_first"}
    assert all("never-read-secrets" in c["rules_before"] for c in result["changed"])


def test_check_shows_the_cypher_it_ran(project):
    done = rulegate("check", "git rm -r src", "--show-cypher", cwd=project)
    assert done.returncode == 2
    out = done.stdout
    assert "Relate ran " in out and "(src/rulegate/queries/<name>.cypher):" in out
    walk = next(line for line in out.splitlines() if line.strip().startswith("gate/applicable"))
    assert '$kind="delete.recursive"' in walk and '$target="src"' in walk and "rows" in walk
    # Without the option, the output is the decision alone.
    assert "Relate ran" not in rulegate("check", "git rm -r src", cwd=project).stdout


def test_health_on_a_committed_rule_set_writes_sarif_and_fails_when_strict(tmp_path):
    sarif = tmp_path / "health.sarif"
    done = rulegate("health", "--rules", str(ORCHARD / "graph.json"), "--root", str(ORCHARD / "files"),
                    "--sarif", str(sarif), "--strict", cwd=tmp_path)
    assert done.returncode == 1 and "5 problem(s) found." in done.stdout
    log = json.loads(sarif.read_text())
    assert log["version"] == "2.1.0"
    results = log["runs"][0]["results"]
    assert len(results) == 5
    replaced = next(r for r in results if r["ruleId"] == "replaced-but-still-written-down")
    where = replaced["locations"][0]["physicalLocation"]
    assert where["artifactLocation"]["uri"] == "AGENTS.md" and where["region"]["startLine"] == 12
    assert {r["id"] for r in log["runs"][0]["tool"]["driver"]["rules"]} == {r["ruleId"] for r in results}
    # Not strict: the same problems are listed, and the exit code is 0.
    assert rulegate("health", "--rules", str(ORCHARD / "graph.json"), "--root", str(ORCHARD / "files"), cwd=tmp_path).returncode == 0


def test_this_repositorys_own_rule_set_is_healthy(tmp_path):
    done = rulegate("health", "--rules", str(ROOT / "docs" / "self" / "graph.json"), "--root", str(ROOT), "--strict", cwd=tmp_path)
    assert done.returncode == 0 and "No problems found." in done.stdout


def test_the_oracle_agrees_with_the_graph_on_the_orchard_samples():
    spec = importlib.util.spec_from_file_location("oracle", ROOT / "scripts" / "oracle.py")
    oracle = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(oracle)
    steps, walks, differences = oracle.replay(ORCHARD)
    assert steps == 60 and walks > steps and differences == []


def test_the_oracle_notices_a_wrong_walk():
    spec = importlib.util.spec_from_file_location("oracle", ROOT / "scripts" / "oracle.py")
    oracle = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(oracle)
    plain = oracle.Oracle(json.loads((ORCHARD / "graph.json").read_text()))
    params = {"kind": "delete", "scope": "repo:orchard", "target": "src/app.py", "subtree": False,
              "resources": [], "all_resources": [], "destinations": []}
    assert "backup-before-delete" in plain.applicable(params)
    assert "backup-before-delete" not in plain.applicable({**params, "kind": "file.read"})


def test_start_here_shows_what_its_five_minute_commands_print(tmp_path):
    """Every line of START_HERE.md's "You should see" block (lines with ... aside) is printed, in order, by its commands."""
    import re
    import shutil

    text = (ROOT / "START_HERE.md").read_text()
    section = text.split("## 5 minutes", 1)[1].split("\n## ", 1)[0]
    commands = re.search(r"```sh\n(.*?)```", section, re.S).group(1).split("\n")
    expected = re.search(r"You should see:\n\n```text\n(.*?)```", section, re.S).group(1)
    shutil.copytree(ORCHARD, tmp_path / "examples" / "orchard")
    here, printed = tmp_path, []
    for line in filter(None, (c.strip() for c in commands)):
        if line.startswith("pip "):
            continue
        if line.startswith("cd "):
            here = here / line[3:]
            continue
        args = __import__("shlex").split(line)
        assert args[0] == "rulegate"
        printed += rulegate(*args[1:], cwd=here).stdout.splitlines()
    printed = [p.strip() for p in printed]
    at = 0
    for want in (w.strip() for w in expected.splitlines()):
        if not want or "..." in want:
            continue
        assert want in printed[at:], f"START_HERE.md says {want!r}, the commands do not print it there"
        at = printed.index(want, at) + 1


@pytest.mark.parametrize("steps, said", [
    ("[]", "sessions"), ("{}", "sessions"), ('{"sessions": [{"name": "a", "steps": [{"tool": "Read"}]}]}', "path"),
    ('{"files": ["../outside.txt"], "sessions": []}', "inside the repository"),
    ('{"folders": ["/outside"], "sessions": []}', "inside the repository"),
])
def test_a_steps_file_of_another_shape_is_refused_before_anything_is_made(steps, said, tmp_path):
    db = store.connect(":memory:")
    (tmp_path / "work").mkdir()
    with pytest.raises(whatif.WhatIfError, match=said):
        whatif.run(db, json.loads(steps), ["no-force-push"], tmp_path / "work", throwaway=True)
    assert not (tmp_path / "outside.txt").exists()


def test_a_step_that_fails_does_not_count_as_done(tmp_path):
    db = store.connect(":memory:")
    store.load_file(db, ORCHARD / "graph.json")
    steps = [{"tool": "Bash", "command": "./scripts/backup.sh src/a.py", "fails": True}, {"tool": "Bash", "command": "rm src/a.py"}]
    scenarios = {"files": ["src/a.py"], "tools": ["scripts/backup.sh"], "sessions": [{"name": "s", "steps": steps}]}
    result = whatif.run(db, scenarios, ["backup-before-delete"], tmp_path, throwaway=True)
    assert [(c["step"], c["before"], c["after"]) for c in result["changed"]] == [(1, "do_first", "allow")]


def test_sarif_names_each_file_from_the_top_of_the_checkout(tmp_path):
    service = tmp_path / "my service"
    service.mkdir()
    (service / "AGENTS.md").write_text((ORCHARD / "files" / "AGENTS.md").read_text())
    (tmp_path / "rules.json").write_text((ORCHARD / "graph.json").read_text())
    done = rulegate("health", "--rules", "rules.json", "--root", "my service", "--sarif", "out/health.sarif", cwd=tmp_path)
    assert done.returncode == 0, done.stderr
    results = json.loads((tmp_path / "out" / "health.sarif").read_text())["runs"][0]["results"]
    places = {r["locations"][0]["physicalLocation"]["artifactLocation"]["uri"] for r in results}
    assert places == {"my%20service/AGENTS.md", "rules.json"}
