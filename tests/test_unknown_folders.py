"""A command that changes folder first: a folder Rulegate can work out ($(git rev-parse --show-toplevel), $(pwd),
$PWD, $OLDPWD, dirname of a known path) is filled in, so the repository's rules meet the paths after it; a folder it
cannot ($REPO_ROOT, $(dirname "$0")) is read as the top of the repository, and what that lets through is asked about."""

import os
import uuid

import pytest

from gate_setups import bash, clinic, orchard, run_explained  # noqa: F401  (fixtures)

TOP = '"$(git rev-parse --show-toplevel)"'


# --- folders worked out from where the command runs -------------------------------------------------------------------

@pytest.mark.parametrize("command", [
    f"cd {TOP} && rm -rf data/raw",
    "cd $(git rev-parse --show-toplevel) && rm -rf data/raw",
    "cd `git rev-parse --show-toplevel` && rm -rf data/raw",
    f"pushd {TOP} && rm -rf data/raw",
    'cd "$(pwd)" && rm -rf data/raw',
    'cd "$PWD" && rm -rf data/raw',
    f"cd {TOP}/data && rm -rf raw",
    f"(cd {TOP} && rm -rf data/raw)",
    f"git -C {TOP} rm -r -q data/raw",
    'rm -rf "$(git rev-parse --show-toplevel)/data/raw"',
    f"cd {TOP} && head -5 data/raw/*.csv",
    f"cd {TOP} && python3 -c \"import shutil; shutil.rmtree('data/raw')\"",
    f"cd {TOP} && echo x > infra/main.tf",
    'cd data && cd "$OLDPWD" && rm -rf data/raw',
    'cd "$(dirname data/raw/intake_2026-11.csv)" && rm -f intake_2026-11.csv',
])
def test_a_folder_worked_out_meets_the_repository_rules(clinic, command):
    db, repo = clinic
    assert bash(db, repo, command) == "block"


def test_the_top_of_the_repository_is_spelled_as_the_working_folder_spells_it(clinic, tmp_path_factory):
    # git names the top by its real path (/private/var/...); called through a link, it is still the repository.
    db, repo = clinic
    link = tmp_path_factory.mktemp("links") / "repo-link"
    os.symlink(repo, link)
    assert bash(db, link, f"cd {TOP} && rm -rf data/raw") == "block"


def test_steps_run_after_a_folder_worked_out_still_count(orchard):
    db, repo = orchard
    session = uuid.uuid4().hex
    assert bash(db, repo, f"cd {TOP} && ./scripts/backup.sh src && rm -rf src", session) == "allow"
    session = uuid.uuid4().hex
    assert bash(db, repo, 'scripts/backup.sh "$(git rev-parse --show-toplevel)/docs"', session) == "allow"
    assert bash(db, repo, f"cd {TOP} && rm -rf docs", session) == "allow"
    assert bash(db, repo, f"cd {TOP} && rm -rf src", session) == "do_first"


def test_an_approved_backup_named_through_the_top_does_not_lift_a_never_delete_rule(orchard):
    db, repo = orchard
    session = uuid.uuid4().hex
    assert bash(db, repo, 'scripts/backup.sh "$(git rev-parse --show-toplevel)/data/orders"', session) == "allow"
    assert bash(db, repo, f"cd {TOP}/data && rm -rf orders", session) == "block"
    assert bash(db, repo, f"cd {TOP} && rm -rf data/orders", session) == "block"
    assert bash(db, repo, f"cd {TOP} && rm -rf src", session) == "do_first"


# --- folders Rulegate cannot work out -------------------------------------------------------------------------------

@pytest.mark.parametrize("command", [
    'cd "$REPO_ROOT" && rm -rf data/raw',
    'cd "$(dirname "$0")" && rm -rf data/raw',
    'cd "$X" && cd data && rm -rf raw',
    'env -C "$DIR" rm -rf data/raw',
    'git -C "$DIR" rm -r -q data/raw',
    'cd - && rm -rf data/raw',
])
def test_a_folder_not_worked_out_is_read_from_the_top(clinic, command):
    db, repo = clinic
    assert bash(db, repo, command) == "block"


@pytest.mark.parametrize("command", [
    'cd "$REPO_ROOT" && cat README.md',
    'cd "$(dirname "$0")" && rm -rf raw',
    "cd $(some_tool --where) && rm -rf raw",
    'env -C "$DIR" rm -rf raw',
    '(cd "$X" && echo hi > notes.txt)',
    'cd "$X" && cd .. && cat README.md',
])
def test_what_would_pass_only_because_the_folder_is_not_known_is_asked(clinic, command):
    db, repo = clinic
    worst, why = run_explained(db, repo, command)
    assert worst == "ask"
    assert "changes to a folder Rulegate cannot work out" in why


@pytest.mark.parametrize("command", [
    'cd "$X" && ls', 'cd "$X" && pytest -q', 'cd "$X" && git status', "cd /tmp && ls",
])
def test_commands_whose_place_no_rule_cares_about_pass_in_an_unknown_folder(clinic, command):
    db, repo = clinic
    assert bash(db, repo, command) == "allow"


def test_an_absolute_path_after_an_unknown_folder_is_read_as_it_is(clinic):
    db, repo = clinic
    assert bash(db, repo, f'cd "$X" && cat {repo}/README.md') == "allow"
    assert bash(db, repo, f'cd "$X" && rm -rf {repo}/data/raw') == "block"


def test_a_subshell_folder_does_not_leak(clinic):
    db, repo = clinic
    assert bash(db, repo, '(cd "$X" && ls); cat README.md') == "allow"


# --- ordinary sessions are unchanged ----------------------------------------------------------------------------------

@pytest.mark.parametrize("command", [
    f"cd {TOP} && git status", f"cd {TOP} && pytest -q", f"cd {TOP} && cat README.md", "cd data/deid && ls",
    'cd "$(git rev-parse --show-toplevel)/pipelines" && python3 run.py --help', "cd - ", "pushd data && popd && ls",
])
def test_ordinary_folder_changes_still_pass(clinic, command):
    db, repo = clinic
    assert bash(db, repo, command) == "allow"
