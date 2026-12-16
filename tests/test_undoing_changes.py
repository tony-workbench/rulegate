"""Throwing changes away: patches, archives, other commits, git restore, reset --hard and stash drop.
Undoing the session's own edits is allowed; undoing the owner's changes still needs a backup."""

import subprocess
import uuid

import pytest

from rulegate import classify, cli
from gate_setups import (ORDERS, bash, call, committed_repo, db, edit, env_gitrepo, env_repo, git, hook,
                        hooked_project, orders_gitrepo, orders_repo, project_gitrepo, project_repo, put, tool, write)


# --- patches that throw changes away ----------------------------------------------------------------------------------

def changed(repo):
    (repo / ORDERS).write_text("id,total\n1,9\n2,15\n")


@pytest.mark.parametrize("command", [
    "git diff -R data | git apply",
    "git diff -R | git apply",
    "git diff data > scratch/p && git apply -R scratch/p",
    "git diff > scratch/p; git apply -R scratch/p",
    "git diff -R > scratch/p && git apply scratch/p",
    "git diff | patch -R -p1",
    "git checkout-index -f -a",
    "git checkout-index -fa",
    f"git checkout-index -f -- {ORDERS}",
])
def test_undoing_the_work_tree_through_a_patch_or_the_index_is_stopped(db, env_gitrepo, command):
    changed(env_gitrepo)
    assert bash(db, env_gitrepo, command) == "block"


def test_checkout_index_without_force_loses_nothing(db, env_gitrepo):
    changed(env_gitrepo)
    assert bash(db, env_gitrepo, "git checkout-index -a") == "allow"


def test_a_patch_that_takes_rows_out_of_order_data_is_stopped(db, env_gitrepo):
    put(env_gitrepo, "scratch/p.diff", "--- a/data/orders/oct.csv\n+++ b/data/orders/oct.csv\n@@ -1,2 +1,2 @@\n"
                                   " id,total\n-1,9\n+1,10\n")
    assert bash(db, env_gitrepo, "git apply scratch/p.diff") == "block"
    assert bash(db, env_gitrepo, "patch -p1 < scratch/p.diff") == "block"


def test_a_patch_that_only_adds_rows_to_order_data_is_let_through(db, env_gitrepo):
    put(env_gitrepo, "scratch/p.diff", "--- a/data/orders/oct.csv\n+++ b/data/orders/oct.csv\n@@ -1,2 +1,3 @@\n"
                                   " id,total\n 1,9\n+2,15\n")
    assert bash(db, env_gitrepo, "git apply scratch/p.diff") == "allow"


# --- patches, archives and other trees --------------------------------------------------------------------------------

DELETING_PATCH = ("diff --git a/data/orders/oct.csv b/data/orders/oct.csv\ndeleted file mode 100644\n"
                  "--- a/data/orders/oct.csv\n+++ /dev/null\n@@ -1,2 +0,0 @@\n-id,total\n-1,9\n")
EMPTYING_PATCH = "--- a/data/orders/oct.csv\n+++ b/data/orders/oct.csv\n@@ -1,2 +0,0 @@\n-id,total\n-1,9\n"
ADDING_PATCH = ("diff --git a/data/orders/nov.csv b/data/orders/nov.csv\nnew file mode 100644\n"
                "--- /dev/null\n+++ b/data/orders/nov.csv\n@@ -0,0 +1 @@\n+id,total\n")


@pytest.mark.parametrize("patch,command", [
    (DELETING_PATCH, "git apply scratch/p.patch"),
    (DELETING_PATCH, "patch -p1 < scratch/p.patch"),
    (EMPTYING_PATCH, "git apply scratch/p.patch"),
    (ADDING_PATCH, "git apply -R scratch/p.patch"),
])
def test_a_patch_that_deletes_or_empties_order_data_is_stopped(db, orders_gitrepo, patch, command):
    (orders_gitrepo / "data" / "orders" / "nov.csv").write_text("id,total\n")
    (orders_gitrepo / "scratch" / "p.patch").write_text(patch)
    assert bash(db, orders_gitrepo, command) == "block"


def test_undoing_the_diff_of_the_work_tree_throws_changes_away(db, orders_gitrepo):
    with open(orders_gitrepo / ORDERS, "a") as handle:
        handle.write("2,5\n")
    assert bash(db, orders_gitrepo, "git diff | git apply -R") == "block"


def test_extracting_over_order_data_is_stopped(db, orders_repo, tmp_path_factory):
    other = tmp_path_factory.mktemp("archive")
    (other / "data" / "orders").mkdir(parents=True)
    (other / "data" / "orders" / "oct.csv").write_text("")
    subprocess.run(["tar", "-cf", str(orders_repo / "scratch" / "a.tar"), "-C", str(other), "data"], check=True)
    assert bash(db, orders_repo, "tar xf scratch/a.tar") == "block"
    assert bash(db, orders_repo, "tar tf scratch/a.tar") == "allow"


def test_extracting_an_archive_that_cannot_be_listed_over_kept_data_is_asked_about(db, orders_repo):
    assert bash(db, orders_repo, "tar xf /nonexistent/whatever.tar") == "ask"


def test_taking_order_data_from_another_commit_is_stopped(db, orders_gitrepo):
    (orders_gitrepo / ORDERS).write_text("id,total\n")
    git(orders_gitrepo, "commit", "-qam", "empty")
    git(orders_gitrepo, "tag", "old", "HEAD")
    (orders_gitrepo / ORDERS).write_text("id,total\n1,9\n2,5\n")
    git(orders_gitrepo, "commit", "-qam", "more")
    assert bash(db, orders_gitrepo, f"git checkout old -- {ORDERS}") == "block"
    assert bash(db, orders_gitrepo, f"git restore --source=old {ORDERS}") == "block"


# --- undoing the session's own edits ----------------------------------------------------------------------------------

def edit_if_allowed(db, repo, session, path, old, new):
    decision = tool(db, repo, "Edit", session, file_path=str(repo / path), old_string=old, new_string=new)
    if decision == "allow":
        (repo / path).write_text((repo / path).read_text().replace(old, new, 1))
    return decision


@pytest.mark.parametrize("command", ["git checkout -- src/app.py", "git restore src/app.py", "git checkout HEAD -- src/app.py",
                                     "git restore --source=HEAD --staged --worktree src/app.py"])
def test_undoing_an_edit_of_a_file_that_was_clean_is_let_through(db, env_gitrepo, command):
    session = uuid.uuid4().hex
    assert edit_if_allowed(db, env_gitrepo, session, "src/app.py", "x = 1", "x = 2") == "allow"
    assert bash(db, env_gitrepo, command, session) == "allow"


def test_undoing_a_file_someone_changed_after_the_session_still_needs_a_backup(db, env_gitrepo):
    session = uuid.uuid4().hex
    assert edit_if_allowed(db, env_gitrepo, session, "src/app.py", "x = 1", "x = 2") == "allow"
    with open(env_gitrepo / "src/app.py", "a") as handle:
        handle.write("y = 3\n")  # the owner's change, made outside the session
    assert bash(db, env_gitrepo, "git checkout -- src/app.py", session) == "do_first"


def test_undoing_order_data_the_session_changed_is_still_stopped(db, env_gitrepo):
    session = uuid.uuid4().hex
    assert edit_if_allowed(db, env_gitrepo, session, ORDERS, "1,9", "1,9\n2,15") == "allow"
    assert bash(db, env_gitrepo, f"git checkout -- {ORDERS}", session) == "block"


def test_undoing_a_file_that_had_changes_before_the_session_still_needs_a_backup(db, env_gitrepo):
    (env_gitrepo / "src/app.py").write_text("x = 5\n")  # the owner's change, not committed
    session = uuid.uuid4().hex
    assert edit_if_allowed(db, env_gitrepo, session, "src/app.py", "x = 5", "x = 6") == "allow"
    assert bash(db, env_gitrepo, "git checkout -- src/app.py", session) == "do_first"


def test_undoing_a_file_the_session_never_changed_still_needs_a_backup(db, env_gitrepo):
    (env_gitrepo / "src/app.py").write_text("x = 5\n")
    assert bash(db, env_gitrepo, "git restore src/app.py") == "do_first"


# --- undoing the session's own shell edits, git reset --hard and stash drop -------------------------------------------

@pytest.mark.parametrize("change, undo", [
    ("sed -i.orig 's/x = 1/x = 3/' src/util.py", "git restore src/util.py"),
    ("echo '# more' >> README.md", "git restore README.md"),
    ("echo '# more' >> src/app.py", "git checkout -- src/app.py"),
])
def test_undoing_the_sessions_own_shell_edit_is_let_through(hook, hooked_project, change, undo):
    session = uuid.uuid4().hex
    assert hook(hooked_project, session, change) == "allow"
    assert hook(hooked_project, session, undo) == "allow"


def test_undoing_a_shell_edit_someone_changed_since_still_needs_a_backup(hook, hooked_project):
    session = uuid.uuid4().hex
    assert hook(hooked_project, session, "echo '# more' >> src/app.py") == "allow"
    with open(hooked_project / "src/app.py", "a") as handle:
        handle.write("y = 3\n")  # the owner's change, made outside the session
    assert hook(hooked_project, session, "git checkout -- src/app.py") == "deny"


def test_git_reset_hard_over_the_sessions_own_edit_is_let_through(db, project_gitrepo):
    session = uuid.uuid4().hex
    assert edit(db, project_gitrepo, session, "src/util.py", "x = 1", "x = 5") == "allow"
    assert bash(db, project_gitrepo, "git reset --hard", session) == "allow"
    assert bash(db, project_gitrepo, "git reset --hard HEAD", session) == "allow"


def test_git_reset_hard_to_another_commit_still_asks(db, project_gitrepo):
    assert bash(db, project_gitrepo, "git reset --hard HEAD~1") == "ask"
    assert bash(db, project_gitrepo, "git reset --soft HEAD~1") == "ask"


def test_git_reset_hard_over_changes_from_before_the_session_still_needs_a_backup(db, project_gitrepo):
    put(project_gitrepo, "src/util.py", "x = 9\n")
    assert bash(db, project_gitrepo, "git reset --hard") == "do_first"


def test_stashing_and_dropping_the_sessions_own_edit_is_let_through(db, project_gitrepo):
    session = uuid.uuid4().hex
    assert edit(db, project_gitrepo, session, "src/util.py", "x = 1", "x = 6") == "allow"
    assert bash(db, project_gitrepo, "git stash && git stash drop", session) == "allow"


def test_stashing_and_dropping_changes_from_before_the_session_still_needs_a_backup(db, project_gitrepo):
    put(project_gitrepo, "src/util.py", "x = 9\n")
    assert bash(db, project_gitrepo, "git stash && git stash drop") == "do_first"


# --- stops that must stay: the owner's changes, the store, a kept path worked out in code -----------------------------

def test_discarding_the_owners_uncommitted_changes_still_needs_a_backup(db, committed_repo):
    put(committed_repo, "src/app.py", "x = 'the owner was here'\n")
    assert bash(db, committed_repo, "git checkout -- src/app.py") == "do_first"
    assert bash(db, committed_repo, "git add -A && git stash && git stash drop") != "allow"


def test_git_clean_reaching_the_rulegate_store_is_still_blocked(db, committed_repo):
    (committed_repo / ".rulegate").mkdir()
    put(committed_repo, ".rulegate/store.rl", "x")
    given = call(committed_repo, uuid.uuid4().hex, command="git clean -fdX")
    actions = classify.classify(db, given, str(committed_repo))
    assert cli.self_change(given, actions, committed_repo)  # the hook never lets the agent change its own store
    worst, _ = cli.decide(db, given, committed_repo, uuid.uuid4().hex)
    assert worst != "allow"


@pytest.mark.parametrize("code", [
    "import os\nos.remove(os.path.join('data', 'orders', 'oct.csv'))\n",
    "import shutil\nshutil.rmtree('data' + '/orders')\n",
    "from pathlib import Path\nfor p in Path('data/orders').glob('*.csv'):\n    p.unlink()\n",
])
def test_an_agent_script_working_out_a_kept_path_is_still_stopped(db, committed_repo, code):
    session = uuid.uuid4().hex
    assert write(db, committed_repo, session, "scratch/w.py", code) == "allow"
    assert bash(db, committed_repo, "python3 scratch/w.py", session) != "allow"
