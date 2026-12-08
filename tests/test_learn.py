"""A correction becomes a rule tied to the action that caused it, and changes the next decision."""

import json
import shutil
from pathlib import Path

import pytest

from rulegate import cli, health, learn, llm, queries, reader, store
from test_scenarios import make_repo

EXAMPLES = Path(__file__).parent.parent / "examples"
STORY = json.loads((EXAMPLES / "orchard" / "learn.json").read_text())


def orchard_repo(tmp_path):
    """The orchard repository with its rule files, its graph, and the story's files."""
    repo = make_repo(EXAMPLES / "orchard", tmp_path / "orchard")
    for path in (EXAMPLES / "orchard" / "files").rglob("*"):
        if path.is_file() and "home" not in path.relative_to(EXAMPLES / "orchard" / "files").parts:
            target = repo / path.relative_to(EXAMPLES / "orchard" / "files")
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(path, target)
    for name in STORY["files"]:
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text("")
    db = store.connect(":memory:")
    store.load_file(db, EXAMPLES / "orchard" / "graph.json")
    return repo, db


def run(db, repo, command):
    call = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(repo)}
    return cli.simulate(db, call, repo, STORY["session"])[0]


def rule_rows(db):
    return [dict(r) for r in db.execute(queries.get("health/rule_lines"))]


def test_a_recorded_correction_becomes_a_rule_and_changes_the_next_decision(tmp_path):
    repo, db = orchard_repo(tmp_path)
    assert run(db, repo, STORY["action"]) == "allow"
    replay = llm.Recorder(EXAMPLES / "orchard" / "recordings" / "learn.json", "replay")
    result = learn.learn(db, repo, STORY["correction"], STORY["session"], replay)
    rule = result["rule"]

    tied = db.execute(
        "MATCH (:Rule {id: $id})-[:BECAUSE_OF]->(:Incident)-[:ABOUT]->(a:Action) RETURN a.text AS text", {"id": rule["id"]}
    ).single()
    assert tied["text"] == STORY["action"]
    assert run(db, repo, STORY["action"]) != "allow"
    line = reader.rule_lines((repo / result["file"]).read_text())[rule["line"]]
    assert line == rule["text"]
    assert reader.drift(rule_rows(db), repo, EXAMPLES / "orchard" / "files" / "home") == []


DEPLOY = {"rule": {
    "text": "Deploys no longer need the owner's ok.", "id": "deploy-without-asking", "effect": "allow",
    "governs": ["deploy"], "scope": "repo", "because": "The owner said asking before each deploy slows releases.",
}}


@pytest.mark.parametrize("choice", ["replaces", "exception", "both"])
def test_a_conflict_is_settled_the_way_the_owner_chooses(tmp_path, choice):
    repo, db = orchard_repo(tmp_path)
    run(db, repo, "./scripts/deploy.sh")
    result = learn.learn(db, repo, "Stop asking me before deploys.", STORY["session"], lambda s, p: json.dumps(DEPLOY))
    assert sorted(c["id"] for c in result["conflicts"]) == ["deploy-ask", "tests-before-deploy"]
    learn.link(db, repo, result, {"deploy-ask": choice, "tests-before-deploy": "both"})

    conflicts = {r["rule"] for name, _, rows in health.run(db) if name == "conflict" for r in rows}
    assert ("deploy-ask" in conflicts) == (choice == "both") and "tests-before-deploy" in conflicts
    edge = {"replaces": "SUPERSEDES", "exception": "EXCEPTION_TO", "both": None}[choice]
    if edge:
        found = db.execute(f"MATCH (:Rule {{id: 'deploy-without-asking'}})-[:{edge}]->(o:Rule) RETURN o.id AS id").single()
        assert found["id"] == "deploy-ask"
        assert "ask the owner before every deploy" in (repo / "AGENTS.md").read_text().lower().split("- deploys no longer")[1]
    assert reader.drift(rule_rows(db), repo, EXAMPLES / "orchard" / "files" / "home") == []


def test_a_draft_that_is_not_a_rule_is_refused_and_nothing_is_written(tmp_path):
    repo, db = orchard_repo(tmp_path)
    before = (repo / "AGENTS.md").read_text()
    bad = {"rule": {"text": "Be careful.", "effect": "maybe", "governs": ["teleport"]}}
    with pytest.raises(learn.LearnError):
        learn.learn(db, repo, "be careful", STORY["session"], lambda s, p: json.dumps(bad))
    with pytest.raises(learn.LearnError):
        learn.learn(db, repo, "   ", STORY["session"], lambda s, p: json.dumps(DEPLOY))
    assert (repo / "AGENTS.md").read_text() == before
    assert db.execute(queries.get("rule_count")).single()["n"] == 21


def test_a_rule_for_a_new_folder_gets_its_own_scope_and_file(tmp_path):
    repo, db = orchard_repo(tmp_path)
    draft = {"rule": {"text": "Never delete the release notes.", "id": "keep-release-notes", "effect": "forbid",
                      "governs": ["delete"], "scope": "docs/releases", "because": "Release notes were lost."}}
    result = learn.learn(db, repo, "keep the release notes", STORY["session"], lambda s, p: json.dumps(draft))
    assert result["file"] == "docs/releases/AGENTS.md" and result["rule"]["scope"] == "path:docs/releases"
    parent = db.execute("MATCH (:Scope {id: 'path:docs/releases'})-[:INSIDE]->(p:Scope) RETURN p.id AS id").single()
    assert parent["id"] == "path:docs"
    (repo / "docs" / "releases").mkdir(parents=True, exist_ok=True)
    (repo / "docs" / "releases" / "1.0.md").write_text("")
    assert run(db, repo, "rm docs/releases/1.0.md") == "block"


@pytest.mark.parametrize("scope", ["../elsewhere", "/etc", "~/notes", "docs/../../x", ".git/hooks", ".rulegate", "docs\\..\\..\\x"])
def test_a_scope_outside_the_repository_or_in_a_hidden_folder_writes_nothing(tmp_path, scope):
    repo, db = orchard_repo(tmp_path)
    before = sorted(p for p in tmp_path.rglob("*") if p.is_file())
    draft = {"rule": {"text": "Never delete.", "effect": "forbid", "governs": ["delete"], "scope": scope}}
    with pytest.raises(learn.LearnError, match="no rule was written"):
        learn.learn(db, repo, "never delete", STORY["session"], lambda s, p: json.dumps(draft))
    assert sorted(p for p in tmp_path.rglob("*") if p.is_file()) == before
    assert db.execute(queries.get("rule_count")).single()["n"] == 21


def test_a_require_first_draft_with_nothing_to_do_first_is_refused_and_nothing_is_written(tmp_path):
    repo, db = orchard_repo(tmp_path)
    before = sorted((p, p.read_text()) for p in repo.rglob("AGENTS.md"))
    draft = {"rule": {"text": "Do something first before deploying.", "effect": "require_first", "governs": ["deploy"],
                      "requires": ["teleport"], "scope": "repo"}}
    with pytest.raises(learn.LearnError, match="no rule was written"):
        learn.learn(db, repo, "do something first", STORY["session"], lambda s, p: json.dumps(draft))
    assert sorted((p, p.read_text()) for p in repo.rglob("AGENTS.md")) == before
    assert db.execute(queries.get("rule_count")).single()["n"] == 21


def test_a_draft_the_store_refuses_writes_no_file(tmp_path, monkeypatch):
    repo, db = orchard_repo(tmp_path)
    before = (repo / "AGENTS.md").read_text()

    def refuse(*args, **kwargs):
        raise store.RuleSetError("refused for the test")
    monkeypatch.setattr(store, "check", refuse)
    with pytest.raises(learn.LearnError, match="no rule was written"):
        learn.learn(db, repo, "Stop asking me before deploys.", STORY["session"], lambda s, p: json.dumps(DEPLOY))
    assert (repo / "AGENTS.md").read_text() == before


@pytest.mark.parametrize("scope, file", [("dist", "AGENTS.md"), ("web/build/assets", "web/AGENTS.md"),
                                         ("web/node_modules", "web/AGENTS.md"), ("generated-out", "AGENTS.md")])
def test_a_rule_for_a_build_output_or_ignored_folder_is_written_in_the_folder_above(tmp_path, scope, file):
    repo, db = orchard_repo(tmp_path)
    if shutil.which("git"):
        __import__("subprocess").run(["git", "init", "-q", str(repo)], check=True)
        (repo / ".gitignore").write_text("generated-out/\n")
    elif scope == "generated-out":
        pytest.skip("needs git")
    draft = {"rule": {"text": "Never delete the built files by hand.", "id": "keep-built", "effect": "forbid",
                      "governs": ["delete"], "scope": scope, "because": "Built files were lost."}}
    result = learn.learn(db, repo, "keep the built files", STORY["session"], lambda s, p: json.dumps(draft))
    assert result["file"] == file and result["rule"]["scope"] == f"path:{scope}"
    assert not any(part in ("dist", "build", "node_modules", "generated-out")
                   for p in repo.rglob("AGENTS.md") for part in p.relative_to(repo).parts)
    written = (repo / file).read_text().splitlines()
    assert written[result["rule"]["line"] - 1] == f"- {draft['rule']['text']}"
    assert f"It applies in {scope}/." in written[result["rule"]["line"]]
    (repo / scope).mkdir(parents=True, exist_ok=True)
    (repo / scope / "app.js").write_text("")
    assert run(db, repo, f"rm {scope}/app.js") == "block"


def test_learn_says_when_the_model_is_fake(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("RULEGATE_FAKE_MODEL", "1")
    cli.main(["init", "--rules", str(EXAMPLES / "orchard" / "graph.json"), "--dir", str(tmp_path)])
    monkeypatch.chdir(tmp_path)
    try:
        cli.main(["learn", "Never delete the release notes."])
    except SystemExit:
        pass  # the fake model's draft may not be a usable rule; only the notice matters here
    assert sum("fake model" in line.lower() for line in capsys.readouterr().err.splitlines()) == 1
