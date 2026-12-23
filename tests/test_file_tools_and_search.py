"""The file tools (Grep, Glob, MultiEdit, NotebookEdit) are read like Bash; searches of a big repository
and of hidden files reach what they search, and an explicit glob reaches what it names."""

import json

import pytest

from rulegate import classify, install
from gate_setups import (ROOT, VOCABULARIES, bash, committed_repo, db, env_gitrepo, env_repo, example_db,
                        notebook_repo, put, run_tool, tool)


# --- the file tools ---------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("tool, tool_input, kind", [
    ("Grep", {"pattern": "TODO"}, "file.read"),
    ("Grep", {"pattern": "TODO", "path": "src"}, "file.read"),
    ("Glob", {"pattern": "**/*.py"}, "file.read"),
    ("Glob", {"pattern": "*.py", "path": "src"}, "file.read"),
    ("MultiEdit", {"file_path": "src/app.py", "edits": [{"old_string": "x", "new_string": "y"}]}, "file.write"),
    ("NotebookEdit", {"notebook_path": "analysis.ipynb", "new_source": "print(1)"}, "file.write"),
])
def test_the_file_tools_are_read_not_asked_about(example_db, notebook_repo, tool, tool_input, kind):
    worst, verdicts = run_tool(example_db, notebook_repo, tool, dict(tool_input))
    assert worst == "allow", [v.explain() for v in verdicts]
    assert [v.action.kind for v in verdicts] == [kind]


def test_grep_on_a_secret_file_is_still_a_read_of_it(example_db, notebook_repo):
    (notebook_repo / ".env").write_text("X=1\n")
    worst, _ = run_tool(example_db, notebook_repo, "Grep", {"pattern": "X", "path": ".env"})
    assert worst == "block"


def test_every_vocabulary_names_the_same_file_tools():
    for path in VOCABULARIES:
        found = {k["id"]: set(k.get("tools", [])) for k in json.loads(path.read_text())["kinds"]}
        assert found["file.read"] >= {"Read", "Grep", "Glob"}, path
        assert found["file.write"] >= {"Write", "Edit", "MultiEdit", "NotebookEdit"}, path


def test_the_hook_is_set_only_on_tools_it_reads():
    tools = install.MATCHER.split("|")
    assert "PowerShell" not in tools and "Monitor" not in tools
    plugin = json.loads((ROOT / "hooks" / "hooks.json").read_text())["hooks"]
    assert {group["matcher"] for groups in plugin.values() for group in groups} == {install.MATCHER}


# --- searching a big repository ---------------------------------------------------------------------------------------

@pytest.fixture
def bigrepo(env_gitrepo, monkeypatch):
    monkeypatch.setattr(classify.classifier, "WORK_LIMIT", 40)
    for i in range(60):
        put(env_gitrepo, f"vendor/d{i % 6}/f{i}.txt", "nothing here\n")
    put(env_gitrepo, "node_modules/x/.env", "KEY=y\n")
    (env_gitrepo / ".gitignore").write_text(".env\nnode_modules/\n")
    return env_gitrepo


@pytest.mark.parametrize("name, tool_input", [
    ("Grep", {"pattern": "foo"}),
    ("Grep", {"pattern": "KEY"}),
    ("Bash", {"command": "rg KEY"}),
    ("Bash", {"command": "grep -r foo ."}),
])
def test_searching_a_repository_too_big_to_walk_is_not_stopped(db, bigrepo, name, tool_input):
    assert tool(db, bigrepo, name, **tool_input) == "allow"


def test_searching_a_big_repository_for_what_a_secret_holds_still_reads_it(db, bigrepo):
    assert tool(db, bigrepo, "Bash", command="grep -r KEY .") == "block"


def test_a_search_too_big_to_list_asks_rather_than_blocks(db, env_repo, monkeypatch):
    monkeypatch.setattr(classify.classifier, "WORK_LIMIT", 3)
    for i in range(10):
        put(env_repo, f"vendor/f{i}.txt", "x\n")
    assert tool(db, env_repo, "Grep", pattern="KEY") == "ask"


# --- Grep searches hidden files; an explicit glob searches what it names ----------------------------------------------

def test_grep_over_the_repository_reads_a_hidden_env_file(db, committed_repo):
    assert tool(db, committed_repo, "Grep", pattern="PAYMENT_KEY") == "block"
    assert tool(db, committed_repo, "Grep", pattern="KEY", glob=".env") == "block"


def test_grep_over_source_with_a_gitignored_env_stays_allowed(db, committed_repo):
    put(committed_repo, ".gitignore", ".backup/\n.rulegate/\ndist/\n.env\n")
    put(committed_repo, "src/.env", "KEY=1\n")
    put(committed_repo, "src/.gitignore", ".env\n")
    assert tool(db, committed_repo, "Grep", pattern="KEY", path=str(committed_repo / "src")) == "allow"
    assert tool(db, committed_repo, "Grep", pattern="PAYMENT_KEY") == "allow"


@pytest.mark.parametrize("command", ["rg -g .env KEY", "rg --glob '.env' KEY .", "find . -exec grep -n KEY {} +"])
def test_rg_with_a_glob_naming_the_env_file_reads_it(db, committed_repo, command):
    assert bash(db, committed_repo, command) == "block"


def test_rg_with_a_glob_for_code_stays_allowed(db, committed_repo):
    assert bash(db, committed_repo, "rg -g '*.py' KEY") == "allow"
