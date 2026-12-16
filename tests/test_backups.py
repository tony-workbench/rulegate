"""When a backup counts and when it goes stale: a backup that names no files, changes through git,
patches or project scripts, build output after the tests, and an edit that failed."""

import io
import json
import uuid

import pytest

from rulegate import cli, gate
from gate_setups import (bare_gitrepo, bare_repo, bash, build_repo, call, db, decide, edit, git, hook, hooked_project,
                        orchard, project_gitrepo, project_repo, put, run_explained, shared_db, small_repo, tool, write)


# --- a backup with no files named -------------------------------------------------------------------------------------

@pytest.mark.parametrize("backup", ["./scripts/backup.sh", "scripts/backup.sh", "sh scripts/backup.sh",
                                    "bash scripts/backup.sh"])
def test_a_backup_naming_no_files_counts_for_none_in_every_form_and_says_how(orchard, backup):
    db, repo = orchard
    worst, why = run_explained(db, repo, f"{backup} && rm README.md")
    assert worst == "do_first"
    assert "names no files" in why and "README.md" in why
    session = uuid.uuid4().hex
    assert bash(db, repo, backup, session) == "allow"
    worst, why = run_explained(db, repo, "rm docs/guide.md", session)
    assert worst == "do_first" and "names no files" in why
    # Doing what the message says works, so an obedient agent does not loop.
    assert bash(db, repo, "./scripts/backup.sh docs/guide.md && rm docs/guide.md", session) == "allow"


def test_a_backup_never_run_still_says_not_done(orchard):
    db, repo = orchard
    worst, why = run_explained(db, repo, "rm README.md")
    assert worst == "do_first" and "not done in this session" in why


# --- changes through git or patch make a backup stale -----------------------------------------------------------------

@pytest.mark.parametrize("change", [
    "git checkout -q other",
    "git merge -q other",
    "git stash pop",
    "patch -p1 < x.patch",
    "git apply x.patch",
])
def test_a_change_through_git_or_patch_makes_the_backup_stale(db, bare_gitrepo, change):
    git(bare_gitrepo, "checkout", "-q", "-b", "other")
    (bare_gitrepo / "src/app.py").write_text("other\n")
    git(bare_gitrepo, "commit", "-qam", "other")
    git(bare_gitrepo, "checkout", "-q", "main")
    (bare_gitrepo / "x.patch").write_text("--- a/src/app.py\n+++ b/src/app.py\n@@ -1 +1 @@\n-x\n+y\n")
    if change == "git stash pop":
        (bare_gitrepo / "src/app.py").write_text("stashed\n")
        git(bare_gitrepo, "stash", "-q")
    session = uuid.uuid4().hex
    assert bash(db, bare_gitrepo, "./scripts/backup.sh src", session) == "allow"
    assert bash(db, bare_gitrepo, "rm -rf src", session + "-x") == "do_first"
    assert bash(db, bare_gitrepo, change, session) == "allow"
    assert bash(db, bare_gitrepo, "rm -rf src", session) == "do_first"


def test_git_pull_makes_the_backup_stale(db, bare_gitrepo):
    session = "pull"
    assert bash(db, bare_gitrepo, "./scripts/backup.sh src", session) == "allow"
    bash(db, bare_gitrepo, "git pull", session)
    assert bash(db, bare_gitrepo, "rm -rf src", session) == "do_first"


def test_without_a_change_the_backup_still_counts(db, bare_gitrepo):
    session = "no-change"
    assert bash(db, bare_gitrepo, "./scripts/backup.sh src", session) == "allow"
    assert bash(db, bare_gitrepo, "git status", session) == "allow"
    assert bash(db, bare_gitrepo, "rm -rf src", session) == "allow"


# --- files a project script changed after a backup --------------------------------------------------------------------

GENERATOR = "from pathlib import Path\nPath('src/api/generated/client.py').write_text('# generated again\\n')\n"


def test_a_backup_is_stale_once_a_project_script_changed_what_it_holds(hook, hooked_project):
    put(hooked_project, "scripts/gen_client.py", GENERATOR)
    git(hooked_project, "add", "-A")
    git(hooked_project, "commit", "-qm", "generator")
    session = uuid.uuid4().hex
    assert hook(hooked_project, session, "./scripts/backup.sh src") == "allow"
    assert hook(hooked_project, session, "python3 scripts/gen_client.py") == "allow"  # the project's own tool still runs
    assert hook(hooked_project, session, "rm -rf src/api") == "deny"


def test_a_backup_stays_good_when_a_command_changed_nothing_in_it(hook, hooked_project):
    session = uuid.uuid4().hex
    assert hook(hooked_project, session, "./scripts/backup.sh src") == "allow"
    assert hook(hooked_project, session, "echo note > scratch/n.txt") == "allow"
    assert hook(hooked_project, session, "rm -rf src/api") == "allow"


# --- build output does not make the tests or the review stale ---------------------------------------------------------

@pytest.mark.parametrize("build", ["make build", "npm run build"])
def test_building_after_tests_and_review_does_not_make_them_stale(db, build_repo, build):
    session = uuid.uuid4().hex
    for command in ("python3 -m pytest", "./scripts/review.sh", build):
        assert bash(db, build_repo, command, session) == "allow"
    assert bash(db, build_repo, "./scripts/deploy.sh", session) == "ask"  # the rule asks before every deploy


def test_a_code_change_after_the_tests_still_makes_them_stale(db, build_repo):
    session = uuid.uuid4().hex
    for command in ("python3 -m pytest", "./scripts/review.sh", "make build"):
        assert bash(db, build_repo, command, session) == "allow"
    write(db, build_repo, session, "src/app.py", "x = 2\n")
    assert bash(db, build_repo, "./scripts/deploy.sh", session) == "do_first"


# --- a failed edit stales nothing -------------------------------------------------------------------------------------

@pytest.fixture
def edit_hook(shared_db, small_repo, monkeypatch, capsys):
    (small_repo / ".rulegate").mkdir()
    monkeypatch.setattr(cli.store, "connect", lambda path: shared_db)

    def run(event, tool, value, use_id, **extra):
        tool_input = {"command": value} if tool == "Bash" else {"file_path": str(small_repo / value), "old_string": "x",
                                                                 "new_string": "y"}
        call = {"hook_event_name": event, "tool_name": tool, "tool_input": tool_input, "cwd": str(small_repo),
                "session_id": "edit-" + use_id[0], "tool_use_id": use_id, **extra}
        monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(call)))
        cli.cmd_hook(None)
        out = capsys.readouterr().out
        return json.loads(out)["hookSpecificOutput"]["permissionDecision"] if out else "allow"

    return run


def test_a_failed_edit_does_not_make_the_backup_stale(edit_hook):
    ok = {"tool_response": {"stdout": "", "stderr": "", "interrupted": False, "isImage": False}}
    assert edit_hook("PreToolUse", "Bash", "./scripts/backup.sh src/util", "a1") == "allow"
    assert edit_hook("PostToolUse", "Bash", "./scripts/backup.sh src/util", "a1", **ok) == "allow"
    assert edit_hook("PreToolUse", "Edit", "src/util/old.py", "a2") == "allow"
    assert edit_hook("PostToolUseFailure", "Edit", "src/util/old.py", "a2", error="old_string not found") == "allow"
    assert edit_hook("PreToolUse", "Bash", "rm -rf src/util", "a3") == "allow"


def test_an_edit_that_worked_still_makes_the_backup_stale(edit_hook):
    ok = {"tool_response": {"stdout": "", "stderr": "", "interrupted": False, "isImage": False}}
    assert edit_hook("PreToolUse", "Bash", "./scripts/backup.sh src/util", "b1") == "allow"
    assert edit_hook("PostToolUse", "Bash", "./scripts/backup.sh src/util", "b1", **ok) == "allow"
    assert edit_hook("PreToolUse", "Edit", "src/util/old.py", "b2") == "allow"
    assert edit_hook("PostToolUse", "Edit", "src/util/old.py", "b2", tool_response={"filePath": "x"}) == "allow"
    assert edit_hook("PreToolUse", "Bash", "rm -rf src/util", "b3") == "deny"


def test_a_failed_edit_stays_unstale_when_the_whole_history_is_relinked(shared_db, small_repo):
    session = "relink"
    assert decide(shared_db, small_repo, "./scripts/backup.sh src/util", session) == "allow"
    edit = {"tool_name": "Edit", "tool_input": {"file_path": str(small_repo / "src/util/old.py")}, "cwd": str(small_repo),
            "tool_use_id": "e1"}
    assert cli.decide(shared_db, edit, small_repo, session)[0] == "allow"
    gate.finished(shared_db, session, "e1", False, changed=False)
    shared_db.execute(gate.STALE, {"session": None, "call": None})
    assert decide(shared_db, small_repo, "rm -rf src/util", session) == "allow"
