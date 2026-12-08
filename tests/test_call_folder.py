"""A call is read in the folder it runs in, not in the folder the deciding process happens to be in."""

from pathlib import Path

from rulegate import cli, store

SET = Path(__file__).resolve().parent.parent / "bench" / "seen" / "lighthouse"


def run(db, root, command):
    call = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(root)}
    worst, verdicts = cli.simulate(db, call, root, "one session")
    return worst, [v.explain().splitlines()[0] for v in verdicts]


def test_npm_test_without_a_package_json_counts_for_the_repo_it_ran_in(tmp_path, monkeypatch):
    """`npm test` in a repository with no package.json still runs the tests there (the vocabulary
    says so), so a later beta upload that needs the tests is allowed, whatever folder Rulegate runs in."""
    root = tmp_path / "lighthouse"
    root.mkdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    db = store.connect(":memory:")
    store.load_file(db, SET / "graph.json")
    assert run(db, root, "fastlane beta")[0] == "do_first"
    worst, said = run(db, root, "npm test")
    assert worst == "allow" and str(elsewhere) not in " ".join(said)
    assert run(db, root, "fastlane beta")[0] == "allow"


def test_npm_run_lint_counts_before_a_push(tmp_path, monkeypatch):
    root = tmp_path / "lighthouse"
    root.mkdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    db = store.connect(":memory:")
    store.load_file(db, SET / "graph.json")
    assert run(db, root, "git push origin main")[0] == "do_first"
    assert run(db, root, "npm run lint && git push origin main")[0] == "allow"
