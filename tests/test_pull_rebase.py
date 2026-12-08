"""`git pull` with a rebase (pull.rebase=true, or --rebase) rewrites only the branch's own commits that the remote
does not have. With none ahead of its upstream it rewrites nothing, so it is the plain pull it then is; with some,
or when that cannot be told, it still asks."""

import subprocess

import pytest

from gate_setups import ORCHARD_FILES, bash, git, graph, make, put


@pytest.fixture
def orchard_with_remote(tmp_path):
    repo = tmp_path / "orchard"
    make(repo, ORCHARD_FILES)
    subprocess.run(["git", "init", "-q", "--bare", str(tmp_path / "remote.git")], check=True, capture_output=True)
    git(repo, "remote", "add", "origin", str(tmp_path / "remote.git"))
    git(repo, "push", "-q", "-u", "origin", "main")
    git(repo, "config", "pull.rebase", "true")
    return graph("orchard"), repo


@pytest.mark.parametrize("command", ["git pull", "git pull --rebase", "git pull -r", "git pull --rebase=interactive",
                                     "git pull origin main", "git -c pull.rebase=true pull"])
def test_nothing_local_to_rebase_is_a_plain_pull(orchard_with_remote, command):
    db, repo = orchard_with_remote
    assert bash(db, repo, command) == "allow"


@pytest.mark.parametrize("command", ["git pull", "git pull --rebase", "git pull origin main", "git -c pull.rebase=true pull",
                                     "git config pull.rebase true && git pull"])
def test_local_commits_ahead_still_ask(orchard_with_remote, command):
    db, repo = orchard_with_remote
    put(repo, "README.md", "# changed\n")
    git(repo, "commit", "-qam", "local")
    assert bash(db, repo, command) == "ask"


def test_a_commit_earlier_in_the_same_call_still_asks(orchard_with_remote):
    db, repo = orchard_with_remote
    put(repo, "README.md", "# changed\n")
    assert bash(db, repo, "git commit -qam local && git pull") == "ask"


def test_a_branch_never_fetched_is_not_known_and_asks(orchard_with_remote):
    db, repo = orchard_with_remote
    assert bash(db, repo, "git pull origin feature") == "ask"


def test_no_upstream_pulls_nothing(tmp_path):
    repo = make(tmp_path / "solo", ORCHARD_FILES)
    git(repo, "config", "pull.rebase", "true")
    assert bash(graph("orchard"), repo, "git pull") == "allow"


def test_the_merge_setting_is_still_a_plain_pull(orchard_with_remote):
    db, repo = orchard_with_remote
    git(repo, "config", "pull.rebase", "false")
    put(repo, "README.md", "# changed\n")
    git(repo, "commit", "-qam", "local")
    assert bash(db, repo, "git pull") == "allow"
