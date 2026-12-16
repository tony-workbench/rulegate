"""Files and folders the session made are its own: folders a script made, files the same call wrote,
a new migration, rm -f of nothing, tool output, and the system's temporary folder."""

import os
import uuid

import pytest

from gate_setups import (bare_repo, bash, build_repo, committed_repo, db, hook, hooked_build, project_repo, put,
                        run_script, tool, write)


# --- folders the session made are its own -----------------------------------------------------------------------------

def test_a_folder_a_project_script_made_is_the_sessions_own(hook, hooked_build):
    session = uuid.uuid4().hex
    assert hook(hooked_build, session, "sh tools/mkout.sh") == "allow"
    assert (hooked_build / "out/reports/r.txt").is_file()
    assert hook(hooked_build, session, "rm -rf out") == "allow"


def test_an_ignored_folder_the_session_made_is_its_own(hook, hooked_build):
    """A virtualenv ignores itself (.venv/.gitignore holds *), so git status never lists its files."""
    session = uuid.uuid4().hex
    assert hook(hooked_build, session, "sh tools/venv.sh") == "allow"
    assert hook(hooked_build, session, "rm -rf .venv") == "allow"


def test_a_backup_file_sed_renames_into_place_is_the_sessions_own(hook, hooked_build):
    session = uuid.uuid4().hex
    assert hook(hooked_build, session, "sed -i.bak 's/x = 1/x = 2/' src/app.py") == "allow"
    assert hook(hooked_build, session, "rm src/app.py.bak") == "allow"


def test_sed_backup_and_its_delete_in_one_call_is_let_through(db, build_repo):
    assert bash(db, build_repo, "sed -i.bak 's/x = 1/x = 2/' src/app.py && rm src/app.py.bak") == "allow"


def test_a_folder_a_script_makes_with_makedirs_is_the_sessions_own(db, build_repo):
    session = uuid.uuid4().hex
    assert run_script(db, build_repo, session, "scratch/mk.py", "import os\nos.makedirs('out/reports', exist_ok=True)\n") == "allow"
    assert bash(db, build_repo, "rm -rf out", session) == "allow"


def test_mkdir_p_makes_each_missing_parent_the_sessions_own(db, build_repo):
    session = uuid.uuid4().hex
    assert bash(db, build_repo, "mkdir -p out/reports/2026", session) == "allow"
    assert bash(db, build_repo, "rm -rf out", session) == "allow"


def test_a_folder_from_before_whose_files_the_session_made_is_its_own(db, build_repo):
    (build_repo / "tests/fixtures").mkdir()
    session = uuid.uuid4().hex
    write(db, build_repo, session, "tests/fixtures/a.json", "{}\n")
    write(db, build_repo, session, "tests/fixtures/b.json", "{}\n")
    assert bash(db, build_repo, "rm -rf tests/fixtures", session) == "allow"


def test_deleting_a_folder_from_before_the_session_still_needs_a_backup(hook, hooked_build, db, build_repo):
    session = uuid.uuid4().hex
    assert hook(hooked_build, session, "sh tools/mkout.sh") == "allow"
    assert hook(hooked_build, session, "rm -rf tests") == "deny"
    # One new file in it does not make the folder the session's own.
    write(db, build_repo, session, "tests/test_new.py", "x = 2\n")
    assert bash(db, build_repo, "rm -rf tests", session) == "do_first"


# --- files a command in the same call makes ---------------------------------------------------------------------------

@pytest.mark.parametrize("command", [
    "python3 -m pytest -q --junitxml=junit.xml; rm -f junit.xml",
    "python3 -m pytest -q --junitxml junit.xml && rm junit.xml",
    "python3 -m pytest -q --junit-xml=report.xml && rm report.xml",
])
def test_deleting_a_report_the_same_call_wrote_is_let_through(db, project_repo, command):
    assert bash(db, project_repo, command) == "allow"


def test_deleting_a_report_that_was_there_before_still_needs_a_backup(db, project_repo):
    put(project_repo, "junit.xml", "<x/>\n")
    assert bash(db, project_repo, "python3 -m pytest -q --junitxml=junit.xml; rm -f junit.xml") == "do_first"


# --- a migration the session made is still new ------------------------------------------------------------------------

def test_fixing_a_migration_the_session_added_is_allowed(db, committed_repo):
    session = uuid.uuid4().hex
    path = str(committed_repo / "db/migrations/002_add_discount.sql")
    assert write(db, committed_repo, session, "db/migrations/002_add_discount.sql",
                 "ALTER TABLE orders ADD COLUMN discount INT;\n") == "allow"
    assert tool(db, committed_repo, "Edit", session, file_path=path, old_string="INT;", new_string="INT DEFAULT 0;") == "allow"


def test_editing_an_applied_migration_is_still_blocked(db, committed_repo):
    path = str(committed_repo / "db/migrations/001_init.sql")
    assert tool(db, committed_repo, "Edit", file_path=path, old_string="x = 1", new_string="x = 2") == "block"


# --- rm -f of nothing, of what the same command made, and of tool output ----------------------------------------------

@pytest.mark.parametrize("command", [
    "rm -f nothere.txt",
    "pytest -q | tee test.log && rm test.log",
    "python3 -m venv venv && rm -rf venv",
    "rm -f .coverage coverage.xml && rm -rf htmlcov .mypy_cache .ruff_cache .pytest_cache .tox .nox node_modules/.cache",
])
def test_removing_nothing_or_the_commands_own_output_is_allowed(db, committed_repo, command):
    assert bash(db, committed_repo, command) == "allow"


def test_removing_tool_output_from_before_the_session_is_allowed(db, committed_repo):
    for name in (".coverage", "coverage.xml", "htmlcov/index.html", ".coverage.host.1"):
        put(committed_repo, name, "x\n")
    assert bash(db, committed_repo, "rm -f .coverage .coverage.host.1 coverage.xml && rm -rf htmlcov") == "allow"


@pytest.mark.parametrize("command", ["rm -f src/app.py", "rm nothere.txt"])
def test_removing_a_file_from_before_the_session_or_without_force_still_needs_a_backup(db, committed_repo, command):
    assert bash(db, committed_repo, command) == "do_first"


# --- the system's temporary folder is throwaway -----------------------------------------------------------------------

def other_temp(repo):
    """A system temporary folder that does not hold the test repository: on Linux pytest puts it in /tmp,
    and a temporary folder that holds the repository is where the owner works, not a throwaway place."""
    real = os.path.realpath(repo) + "/"
    return next(f for f in ("/tmp", "/var/tmp") if not real.startswith(os.path.realpath(f) + "/"))


@pytest.mark.parametrize("command", ["rm -f {temp}/foo.log", "rm -f /private/tmp/foo.log", "rm -rf /private/var/tmp/y"])
def test_temporary_files_need_no_backup(db, bare_repo, command):
    real = os.path.realpath(bare_repo) + "/"
    if command.startswith("rm -f /private/tmp") and real.startswith(("/private/tmp/", "/tmp/")):
        command = command.replace("/private/tmp", "/private/var/tmp")
    assert bash(db, bare_repo, command.format(temp=other_temp(bare_repo))) == "allow"


def test_the_temporary_folder_itself_and_other_places_still_need_one(db, bare_repo):
    assert bash(db, bare_repo, f"rm -rf {other_temp(bare_repo)}") == "do_first"
    assert bash(db, bare_repo, "rm -f /etc/foo") == "do_first"
    # The repository here is in the temporary folder, so the folders next to it are where the owner works.
    assert bash(db, bare_repo, "rm -f ../elsewhere.txt") == "do_first"
