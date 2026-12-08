"""Throwing away uncommitted work: every form (git reset --hard, git checkout ., git restore ., git stash drop and
clear) is the delete of each file's changes, judged by the backup rule; only `git reset --hard` (no commit, or HEAD)
is also a reset, so a rule on resetting meets it. Build output, caches and scratch are never what makes it a reset.
git clean deletes only the files `git clean -n` with the same options lists. Undoing only the session's own edits,
or running them on a clean tree, still passes."""

import uuid

import pytest

from gate_setups import bash, clinic, edit, git, orchard, put, run_explained  # noqa: F401  (fixtures)

WHOLE_TREE = ["git reset --hard", "git reset --hard HEAD", "git checkout .", "git checkout -- .", "git restore .",
              "git restore --worktree .", "git stash && git stash drop"]


RESETS = ["git reset --hard", "git reset --hard HEAD"]
WORK_TREE = ["git checkout .", "git checkout -- .", "git restore .", "git restore --worktree .",
             "git stash && git stash drop"]


@pytest.mark.parametrize("command", RESETS)
def test_a_hard_reset_over_the_owners_changes_is_a_reset(clinic, command):
    db, repo = clinic
    put(repo, "pipelines/run.py", "print('the owner was here')\n")
    worst, why = run_explained(db, repo, command)
    assert worst == "ask"
    assert "vcs.history.rewrite" in why and "Ask before rebasing or resetting" in why


@pytest.mark.parametrize("command", WORK_TREE + ["git checkout -- pipelines/run.py"])
def test_discarding_the_work_tree_another_way_is_not_a_reset(clinic, command):
    db, repo = clinic
    put(repo, "pipelines/run.py", "print('the owner was here')\n")
    worst, why = run_explained(db, repo, command)
    assert "vcs.history.rewrite" not in why


@pytest.mark.parametrize("command", WHOLE_TREE)
def test_discarding_changes_to_build_output_only_passes(orchard, command):
    # build/ is the cache resource (SCRATCH_KINDS): made again, so losing it is neither a reset nor a delete to stop.
    db, repo = orchard
    put(repo, "build/out.txt", "1\n")
    git(repo, "add", "-f", "build/out.txt")
    git(repo, "commit", "-qm", "build")
    put(repo, "build/out.txt", "2\n")
    assert bash(db, repo, command) == "allow"


@pytest.mark.parametrize("command", WHOLE_TREE)
def test_throwing_away_the_owners_changes_still_needs_the_backup(orchard, command):
    db, repo = orchard
    put(repo, "src/app.py", "x = 'the owner was here'\n")
    assert bash(db, repo, command) == "do_first"


@pytest.mark.parametrize("command", WHOLE_TREE + ["git stash clear", "git stash drop"])
def test_on_a_clean_tree_nothing_is_lost(clinic, command):
    db, repo = clinic
    assert bash(db, repo, command) == "allow"


@pytest.mark.parametrize("command", WHOLE_TREE)
def test_undoing_only_the_sessions_own_edit_passes(clinic, command):
    db, repo = clinic
    session = uuid.uuid4().hex
    assert edit(db, repo, session, "pipelines/run.py", "print(1)", "print(2)") == "allow"
    assert bash(db, repo, command, session) == "allow"


def test_git_clean_judges_the_files_it_would_delete(orchard):
    db, repo = orchard
    (repo / ".env").unlink()  # the fixture leaves .env untracked; here only the scratch file is
    put(repo, "src/scratch.py", "x = 1\n")
    worst, why = run_explained(db, repo, "git clean -fd")
    assert worst == "do_first" and "src/scratch.py" in why and "src/app.py" not in why
    session = uuid.uuid4().hex
    assert bash(db, repo, "./scripts/backup.sh src/scratch.py", session) == "allow"
    assert bash(db, repo, "git clean -fd", session) == "allow"


def test_git_clean_with_ignored_files_reaches_them_too(orchard):
    db, repo = orchard
    put(repo, ".gitignore", (repo / ".gitignore").read_text() + "build/\n")
    put(repo, "build/out.txt", "x\n")
    (repo / ".env").unlink()
    assert bash(db, repo, "git clean -fd") == "allow"  # build/ is ignored: -fd leaves it
    assert bash(db, repo, "git clean -n -fdx") == "allow"  # a dry run deletes nothing



@pytest.mark.parametrize("command", WORK_TREE)
def test_discarding_changes_a_rule_lets_go_passes(orchard, command):
    # orchard's scratch/ is "yours: write and delete freely"; only git reset --hard would add the reset question.
    db, repo = orchard
    put(repo, "scratch/notes.txt", "changed\n")
    assert bash(db, repo, command) == "allow"
