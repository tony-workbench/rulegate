"""Every step in examples/*/scenarios.json gets the decisions it expects, and health finds exactly the planted problems."""

import io
import json
from pathlib import Path

import pytest

from rulegate import cli, health, store

EXAMPLES = sorted(p.parent for p in (Path(__file__).parent.parent / "examples").glob("*/scenarios.json"))
SESSIONS = [(ex, s) for ex in EXAMPLES for s in json.loads((ex / "scenarios.json").read_text())["sessions"]]


def make_repo(example, root):
    scenarios = json.loads((example / "scenarios.json").read_text())
    for name in scenarios["files"] + scenarios.get("tools", []):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("")
    for name in scenarios.get("folders", []):
        (root / name).mkdir(parents=True, exist_ok=True)
    return root


def open_example(example):
    graph = store.connect(":memory:")
    store.load_file(graph, example / "graph.json")
    return graph


def call_for(step, root):
    cwd = str(root / step.get("cwd", ""))
    if step["tool"] == "Bash":
        return {"tool_name": "Bash", "tool_input": {"command": step["command"]}, "cwd": cwd}
    path = step["path"] if step["path"].startswith(("/", "~")) else str(root / step["path"])
    return {"tool_name": step["tool"], "tool_input": {"file_path": path}, "cwd": cwd}


@pytest.mark.parametrize("example,session", SESSIONS, ids=lambda x: x.name if isinstance(x, Path) else x["name"])
def test_session(example, session, tmp_path):
    db, repo = open_example(example), make_repo(example, tmp_path)
    for number, step in enumerate(session["steps"], 1):
        _, verdicts = cli.simulate(db, call_for(step, repo), repo, session["name"])
        decisions = [v.decision for v in verdicts]
        assert decisions == step["expect"], f"step {number}: {step.get('command') or step.get('path')}\n" + "\n".join(v.explain() for v in verdicts)


@pytest.mark.parametrize("example", EXAMPLES, ids=lambda p: p.name)
def test_health_finds_the_planted_problems(example):
    expected = json.loads((example / "scenarios.json").read_text())["health"]
    found = {name: sorted(r["rule"] for r in rows) for name, _, rows in health.run(open_example(example))}
    assert found == {name: sorted(expected.get(name, [])) for name in found}


def test_why_follows_the_rule_back_to_its_cause():
    db = open_example(next(e for e in EXAMPLES if e.name == "orchard"))
    info = health.why(db, "migrations-append-only")
    assert info["because_of"] and info["replaces"] and info["exceptions"]
    assert info["same_cause"] == ["migrate-after-tests"]


@pytest.mark.parametrize("example", EXAMPLES, ids=lambda p: p.name)
def test_hook_never_approves(example, tmp_path, monkeypatch, capsys):
    db, repo = open_example(example), make_repo(example, tmp_path)
    (repo / ".rulegate").mkdir()
    monkeypatch.setattr(cli.store, "connect", lambda path: db)
    commands = ["ls", "", "echo 'unbalanced", "git push --force"]
    commands += [s["command"] for _, sess in SESSIONS for s in sess["steps"] if s["tool"] == "Bash"]
    for command in commands:
        call = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(repo), "session_id": "h"}
        monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(call)))
        cli.cmd_hook(None)
        out = capsys.readouterr().out
        if out:
            decision = json.loads(out)["hookSpecificOutput"]["permissionDecision"]
            assert decision in {"deny", "ask"}
        assert '"allow"' not in out
    monkeypatch.setattr("sys.stdin", io.StringIO("not json"))
    cli.cmd_hook(None)
    assert json.loads(capsys.readouterr().out)["hookSpecificOutput"]["permissionDecision"] == "ask"


def test_an_approved_ask_counts_as_run(tmp_path, monkeypatch, capsys):
    """A call the hook asked about and the owner approved runs; PostToolUse marks it, so it makes the tests stale."""
    example = next(e for e in EXAMPLES if e.name == "clinic")
    db, repo = open_example(example), make_repo(example, tmp_path)
    (repo / ".rulegate").mkdir()
    monkeypatch.setattr(cli.store, "connect", lambda path: db)

    def hook(event, tool, tool_input, use_id):
        call = {"hook_event_name": event, "tool_name": tool, "tool_input": tool_input,
                "cwd": str(repo), "session_id": "s", "tool_use_id": use_id}
        monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(call)))
        cli.cmd_hook(None)
        out = capsys.readouterr().out
        return json.loads(out)["hookSpecificOutput"]["permissionDecision"] if out else "allow"

    schema = {"file_path": str(repo / "pipelines/ingest/schema/patients.sql")}
    assert hook("PreToolUse", "Bash", {"command": "pytest"}, "t1") == "allow"
    assert hook("PreToolUse", "Bash", {"command": "git push"}, "t0") == "deny"   # the tests have not finished yet
    assert hook("PostToolUse", "Bash", {"command": "pytest"}, "t1") == "allow"    # they ran and passed
    assert hook("PreToolUse", "Edit", schema, "t2") == "ask"
    assert hook("PreToolUse", "Bash", {"command": "git push"}, "t3") == "allow"  # the edit has not run yet
    assert hook("PostToolUse", "Edit", schema, "t2") == "allow"                   # the owner said yes and it ran
    assert hook("PreToolUse", "Bash", {"command": "git push"}, "t4") == "deny"
