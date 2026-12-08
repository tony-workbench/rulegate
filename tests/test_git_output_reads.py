"""git commands that print the lines of the changes they show (git log -p, git show, git diff, git format-patch
--stdout, git stash show -p, git status -v, git add -p) read each file whose changes they print; the forms that
print only names or counts (--stat, --name-only ...) read nothing."""

import pytest

from gate_setups import bash, clinic, git, orchard, put, run_explained  # noqa: F401  (fixtures)

PHI = "data/identified/visits.phi.csv"


@pytest.fixture
def history(clinic):
    """The clinic repository with a patient file committed twice before the session."""
    db, repo = clinic
    put(repo, PHI, "mrn,name\n1,Bob\n")
    git(repo, "add", "-f", PHI)
    git(repo, "commit", "-qm", "visits")
    put(repo, PHI, "mrn,name\n1,Bob\n2,Carol\n")
    git(repo, "add", "-f", PHI)
    git(repo, "commit", "-qm", "more visits")
    return db, repo


@pytest.fixture
def changed_key(orchard):
    """The orchard repository with a key file committed, then changed and not staged."""
    db, repo = orchard
    put(repo, "config/app.pem", "KEY A\n")
    git(repo, "add", "config/app.pem")
    git(repo, "commit", "-qm", "key")
    put(repo, "config/app.pem", "KEY B\n")
    return db, repo


@pytest.mark.parametrize("command", [
    "git log -p", "git log -p -2", "git log --patch -1", "git log -U5 -1", "git show", "git show HEAD",
    "git show HEAD~1", "git diff HEAD~1", "git diff HEAD~1 HEAD", "git diff HEAD~1 -- data/identified",
    f"git log -p --follow {PHI}", "git format-patch -1 --stdout", "git format-patch HEAD~1 --stdout",
    "git whatchanged -p -1", "git show --oneline HEAD",
])
def test_history_that_prints_a_patient_file_is_blocked(history, command):
    db, repo = history
    worst, why = run_explained(db, repo, command)
    assert worst == "block"
    assert f"file.read {PHI}" in why


@pytest.mark.parametrize("command", [
    "git log --stat", "git show --stat", "git diff HEAD~1 --stat", "git log --name-only -2", "git show --name-status",
    "git diff HEAD~1 --shortstat", "git log --oneline", "git log -p -1 -- pipelines", "git format-patch -1",
    "git log -p --stat -1 -- pipelines",
])
def test_names_and_counts_only_pass(history, command):
    db, repo = history
    assert bash(db, repo, command) == "allow"


@pytest.mark.parametrize("command", [
    "git diff", "git diff HEAD", "git diff -- config", "git add -p", "git stash && git stash show -p",
    "git log -p -1", "git show HEAD",
])
def test_changes_to_a_key_file_are_not_printed(changed_key, command):
    db, repo = changed_key
    assert bash(db, repo, command) == "block"


def test_staged_changes_are_read_only_when_something_is_staged(changed_key):
    db, repo = changed_key
    assert bash(db, repo, "git diff --cached") == "allow"  # nothing staged: it prints nothing
    assert bash(db, repo, "git status -v") == "allow"
    git(repo, "add", "config/app.pem")
    assert bash(db, repo, "git diff --cached") == "block"
    assert bash(db, repo, "git status -v") == "block"


def test_ordinary_history_commands_pass(orchard):
    db, repo = orchard
    put(repo, "src/app.py", "x = 2\n")
    for command in ["git diff", "git log -p -3", "git show", "git diff --stat", "git stash show -p",
                    "git diff --no-index src/app.py README.md", "git show HEAD:README.md"]:
        assert bash(db, repo, command) == "allow", command


def test_a_listing_git_cannot_make_is_asked_about(history):
    db, repo = history
    worst, why = run_explained(db, repo, "git log -p no-such-revision")
    assert worst == "ask"
    assert "git could not list" in why
