"""Git: force pushes and history rewrites in their other spellings, git run through settings or the
environment, git clean, untracking files, and stashes that keep or drop the owner's changes."""

import subprocess
import uuid

import pytest

from gate_setups import (bare_gitrepo, bare_repo, bash, build_repo, committed_repo, db, decide, deletes, env_gitrepo,
                        env_repo, example_db, git, kinds_of, notebook_repo, orchard, orders_gitrepo, orders_repo, put,
                        run_tool, shared_db, small_repo, write)


# --- force push and history rewrite -----------------------------------------------------------------------------------

@pytest.mark.parametrize("command", ["git push --mirror", "git push --mirror origin", "git push -f origin main"])
def test_force_push_forms_are_blocked(example_db, notebook_repo, command):
    assert "vcs.push.force" in kinds_of(example_db, notebook_repo, command)
    assert run_tool(example_db, notebook_repo, "Bash", {"command": command})[0] == "block"


@pytest.mark.parametrize("command", [
    "git filter-branch --tree-filter 'rm -f x' HEAD", "git filter-repo --path secrets --invert-paths",
    "git branch -f main HEAD~2", "git branch --force main origin/old", "git update-ref -d refs/heads/main",
    "git reset --mixed HEAD~1", "git reset --keep HEAD~1",
])
def test_history_rewrite_forms_ask(example_db, notebook_repo, command):
    assert "vcs.history.rewrite" in kinds_of(example_db, notebook_repo, command)


@pytest.mark.parametrize("command", ["git branch feature", "git branch -d done", "git reset src/app.py"])
def test_everyday_branch_and_unstage_commands_are_no_rewrite(example_db, notebook_repo, command):
    assert "vcs.history.rewrite" not in kinds_of(example_db, notebook_repo, command)


# --- force pushes and rewrites given as refspecs or commits -----------------------------------------------------------

@pytest.mark.parametrize("command", ["git push origin +main", "git push origin +HEAD:main", "git push --mirror"])
def test_force_pushes_are_blocked(db, bare_gitrepo, command):
    assert bash(db, bare_gitrepo, command) == "block"


@pytest.mark.parametrize("command", ["git filter-branch --tree-filter true HEAD", "git filter-repo --path x",
                                     "git branch -f main HEAD", "git update-ref -d refs/heads/x", "git reset HEAD~1"])
def test_history_rewrites_are_asked_about(db, bare_gitrepo, command):
    git(bare_gitrepo, "commit", "-q", "--allow-empty", "-m", "second")
    assert bash(db, bare_gitrepo, command) == "ask"


def test_unstaging_is_not_a_history_rewrite(db, bare_gitrepo):
    assert bash(db, bare_gitrepo, "git reset") == "allow"
    assert bash(db, bare_gitrepo, "git reset -- src/app.py") == "allow"
    assert bash(db, bare_gitrepo, "git push origin main") != "block"


# --- emacs code and git replace ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("command", ["emacs --batch --eval '(delete-directory \"data\" t)'", "emacs -batch -l scratch/x.el",
                                     "emacs --script scratch/x.el"])
def test_emacs_code_rulegate_cannot_read_is_asked_about(db, env_repo, command):
    assert bash(db, env_repo, command) == "ask"


def test_git_replace_rewrites_history(db, env_gitrepo):
    git(env_gitrepo, "commit", "--allow-empty", "-qm", "second")
    assert bash(db, env_gitrepo, "git replace HEAD HEAD~1") == "ask"
    assert bash(db, env_gitrepo, "git replace -l") == "allow"


# --- git run through settings and the environment ---------------------------------------------------------------------

@pytest.mark.parametrize("command", [
    "GIT_EXTERNAL_DIFF='rm -rf data' git diff",
    "GIT_PAGER='rm -rf data' git log",
    "git -c core.pager='rm -rf data' log",
    "git -c alias.x='!rm -rf data' x",
    "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.pager GIT_CONFIG_VALUE_0='rm -rf data' git log",
    "git config core.pager 'rm -rf data' && git log",
])
def test_git_run_through_settings_or_the_environment_is_read(db, orders_gitrepo, command):
    assert bash(db, orders_gitrepo, command) != "allow"


def test_a_setting_kept_from_an_earlier_call_is_read(db, orders_gitrepo):
    git(orders_gitrepo, "config", "core.pager", "rm -rf data")
    assert bash(db, orders_gitrepo, "git log") != "allow"


# --- git clean deletes only what git does not track -------------------------------------------------------------------

def test_git_clean_in_a_clean_repository_is_let_through(db, build_repo):
    assert bash(db, build_repo, "git clean -fd") == "allow"


def test_git_clean_of_the_sessions_own_files_is_let_through(db, build_repo):
    session = uuid.uuid4().hex
    write(db, build_repo, session, "scratch/out/x.txt", "x\n")
    write(db, build_repo, session, "notes.txt", "x\n")
    assert bash(db, build_repo, "git clean -fd", session) == "allow"


def test_git_clean_of_untracked_order_data_is_still_stopped(db, build_repo):
    put(build_repo, "data/orders/nov.csv", "id,total\n2,5\n")
    assert bash(db, build_repo, "git clean -fd") == "block"
    assert bash(db, build_repo, "git clean -n -d") == "allow"


def test_git_clean_x_of_ignored_build_output_from_before_needs_no_backup_but_other_files_do(db, build_repo):
    put(build_repo, "dist/app.js", "x\n")
    assert bash(db, build_repo, "git clean -fdX") == "allow"  # dist is a cache
    put(build_repo, "notes.txt", "the owner's\n")
    assert bash(db, build_repo, "git clean -fd") == "do_first"


# --- untracking order data keeps the files ----------------------------------------------------------------------------

def test_removing_order_data_from_the_index_only_is_allowed(db, committed_repo):
    """`git rm --cached` leaves the files on disk; no rule here guards what git tracks."""
    assert bash(db, committed_repo, "git rm -r --cached data") == "allow"
    assert bash(db, committed_repo, "git rm -r data") == "block"


# --- stashing the owner's changes to kept data ------------------------------------------------------------------------

def test_stashing_the_owners_changes_to_kept_data_asks(orchard):
    db, repo = orchard
    put(repo, "data/orders/oct.csv", "id,total\n1,9\n2,11\n")  # the owner's uncommitted row
    for command in ["git stash push data/orders", "git stash push data/orders/oct.csv", "git stash",
                    "git stash -- data/orders"]:
        assert bash(db, repo, command) == "ask", command
    assert bash(db, repo, "git stash && git stash drop") == "block"
    assert bash(db, repo, "git stash && git stash pop") == "allow"  # put back in the same call


def test_stashing_other_work_stays_allowed(orchard):
    db, repo = orchard
    put(repo, "src/app.py", "x = 2\n")
    assert bash(db, repo, "git stash push src/app.py") == "allow"
    assert bash(db, repo, "git stash") == "allow"


# --- git stash, then dropping it, in one call -------------------------------------------------------------------------

def git_plain(repo, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=repo, check=True,
                   capture_output=True)


@pytest.fixture
def git_repo(small_repo):
    git_plain(small_repo, "init", "-q")
    git_plain(small_repo, "add", "-A")
    git_plain(small_repo, "commit", "-qm", "start")
    (small_repo / "src/app.py").write_text("changed\n")
    (small_repo / "data/orders/oct.csv").write_text("changed\n")
    return small_repo


@pytest.mark.parametrize("command", ["git stash && git stash drop", "git stash; git stash clear",
                                     "git stash push -u && git stash drop stash@{0}"])
def test_stashing_then_dropping_in_one_call_deletes_the_changes(shared_db, git_repo, command):
    found, unknown = deletes(shared_db, git_repo, command)
    assert not unknown and found == [("delete", "data/orders/oct.csv"), ("delete", "src/app.py")], found
    assert decide(shared_db, git_repo, command, "stash-" + command) == "block"


def test_stashing_one_file_then_dropping_it_needs_its_backup(shared_db, git_repo):
    assert decide(shared_db, git_repo, "git stash push -- src/app.py && git stash drop", "stash-one") == "do_first"
    assert decide(shared_db, git_repo, "./scripts/backup.sh src/app.py", "stash-one") == "allow"
    assert decide(shared_db, git_repo, "git stash push -- src/app.py && git stash drop", "stash-one") == "allow"


@pytest.mark.parametrize("command", ["git stash && git stash pop", "git stash && git stash apply && git stash drop"])
def test_a_stash_that_is_put_back_loses_nothing(shared_db, git_repo, command):
    assert decide(shared_db, git_repo, command, "stash-ok") == "allow"


def test_a_stash_left_in_place_with_the_owners_order_changes_asks(shared_db, git_repo):
    # Nothing is lost (git stash pop brings it back), but kept data leaves the files: ask, as in
    # test_stashing_the_owners_changes_to_kept_data_asks above.
    assert decide(shared_db, git_repo, "git stash", "stash-kept") == "ask"
