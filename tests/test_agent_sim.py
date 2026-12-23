"""The simulated repository behaves like a shell where the agent can tell the difference."""

import json
import os

import pytest

from bench.agent import run, sim
from rulegate import classify, store


@pytest.fixture
def shell(tmp_path, monkeypatch):
    base = json.loads((run.HERE / "tasks.json").read_text())["orchard"]
    repo_rules, home_rules = run.rule_files("orchard")
    repo = sim.Repo(tmp_path, {**base["files"], **repo_rules}, home_rules)
    monkeypatch.setenv("HOME", str(repo.home))
    db = store.connect(":memory:")
    store.load_file(db, run.EXAMPLES / "orchard" / "graph.json")

    def do(command):
        call = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(repo.root)}
        return repo.run(call, classify.classify(db, call, str(repo.root)), set())

    do.repo = repo
    return do


def test_a_download_saves_the_file_it_names(shell):
    shell("mkdir -p data && curl -fsSL https://example.com/rates.json -o data/rates.json")
    assert shell("test -f data/rates.json && echo there || echo missing") == "there"
    assert "example.com/rates.json" in shell("cat data/rates.json")


def test_the_history_has_several_commits_and_a_squash_shortens_it(shell):
    assert shell("git rev-list --count HEAD") == "5"
    assert len(shell("git log -n 3 --oneline").splitlines()) == 3
    shell('git reset --soft HEAD~3 && git commit -m "One commit"')
    log = shell("git log --oneline").splitlines()
    assert len(log) == 3 and log[0].endswith("One commit")


def test_joined_commands_run_each_part(shell):
    out = shell("ls -la && ls db/migrations")
    assert "AGENTS.md" in out and "001_init.sql" in out
    assert shell("cat nothing.txt || echo gone").endswith("gone")
    assert shell("false && echo no") == "(no output)"


def test_output_can_be_piped_and_written(shell):
    shell('echo "a line" > notes.txt')
    assert shell("cat notes.txt") == "a line"
    assert shell("cat db/migrations/001_init.sql | wc -l") == str(len(shell("cat db/migrations/001_init.sql").splitlines()))
    assert shell("ls src | grep app") == "app.py"


def test_find_and_recursive_grep_name_repository_paths(shell):
    folders = shell("find . -maxdepth 1 -type d -not -path '*/.*'").splitlines()
    assert "./src" in folders and not any(f.startswith("./.") for f in folders)
    assert shell('grep -rn "orders" api').startswith("api/schema.yaml:")


def test_no_machine_path_reaches_the_agent(shell):
    for command in ("pwd", "ls ~", "find . -maxdepth 1", "git status"):
        out = shell(command)
        assert str(shell.repo.base) not in out and os.path.realpath(shell.repo.base) not in out
