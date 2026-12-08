"""Everyday work that must not be stopped: local curl, renames the session made, terraform fmt -check,
.env.example, searches, --version, dry runs, deletes of nothing, and read-only pathlib code."""

import uuid

import pytest

from rulegate import cli
from gate_setups import (ORDERS, bash, call, clinic, committed_repo, db, git, orchard, orders_gitrepo, orders_repo,
                        put, tool)


# --- local curl, git mv of the session's file, terraform fmt -check, .env.example ------------------------

@pytest.mark.parametrize("command", [
    "curl -s localhost:8000/health", "curl -s http://127.0.0.1:8000/health", "curl -s 'http://[::1]:8000/'",
    "curl -sf -o /dev/null -w '%{http_code}' http://localhost:3000/", "wget -qO- http://localhost:8080/",
    "cat .env.example", "git clone ../orchard ../orchard-copy",
])
def test_ordinary_local_work_is_allowed(orchard, command):
    db, repo = orchard
    assert bash(db, repo, command) == "allow"


@pytest.mark.parametrize("command", [
    "curl -s https://example.org", "curl localhost:8000 https://example.org", "curl -x localhost:8080 https://x.org",
    "curl http://localhost.example.org/", "curl http://localhost@example.org/",
])
def test_the_internet_is_still_the_internet(orchard, command):
    db, repo = orchard
    assert bash(db, repo, command) == "ask"


def test_the_secret_rule_still_holds_for_real_env_files(orchard):
    db, repo = orchard
    for command in ["cat .env", "cat .env.local", "cp .env .env.example"]:
        assert bash(db, repo, command) == "block", command


def test_a_file_the_session_renamed_with_git_mv_stays_its_own(orchard):
    db, repo = orchard
    session = uuid.uuid4().hex
    cli.simulate(db, call(repo, session, "Write", file_path=str(repo / "src/helper.py"), content="x = 1\n"), repo, session)
    put(repo, "src/helper.py", "x = 1\n")
    assert bash(db, repo, "git add src/helper.py", session) == "allow"
    git(repo, "add", "src/helper.py")
    assert bash(db, repo, "git mv src/helper.py src/helper2.py", session) == "allow"
    git(repo, "mv", "src/helper.py", "src/helper2.py")
    assert bash(db, repo, "rm src/helper2.py", session) == "allow"


def test_git_mv_of_kept_data_is_still_its_delete(orchard):
    db, repo = orchard
    assert bash(db, repo, "git mv data/orders/oct.csv scratch/oct.csv") == "block"
    assert bash(db, repo, "git mv src/app.py src/main.py") == bash(db, repo, "mv src/app.py src/main.py")


def test_terraform_fmt_check_only_reads(clinic):
    db, repo = clinic
    for command in ["terraform fmt -check infra", "terraform fmt -check", "terraform validate"]:
        assert bash(db, repo, command) == "allow", command
    assert bash(db, repo, "terraform fmt infra") == "ask"


# --- searches, versions, renames, dry runs, deletes of nothing, a failed init ----------------------------

def test_searching_the_repo_with_a_secret_at_its_root_is_let_through(db, orders_gitrepo):
    """F1: Glob and Grep with no path, and grep that leaves .env out, do not read .env."""
    (orders_gitrepo / ".env").write_text("KEY=1\n")
    (orders_gitrepo / ".gitignore").write_text(".env\n")
    assert tool(db, orders_gitrepo, "Glob", pattern="**/*.py") == "allow"
    assert tool(db, orders_gitrepo, "Grep", pattern="TODO") == "allow"
    assert bash(db, orders_gitrepo, "grep -rn --exclude=.env TODO .") == "allow"
    assert bash(db, orders_gitrepo, "rg KEY") == "allow"


@pytest.mark.parametrize("command", ["npm --version", "python3 -m pytest --version", "cargo --version", "go version",
                                     "twine --version", "pip -V"])
def test_asking_a_program_its_version_is_let_through(db, orders_repo, command):
    """F2."""
    assert bash(db, orders_repo, command) == "allow"


def test_renaming_a_file_within_its_folder_needs_no_backup(db, orders_repo):
    """F4."""
    assert bash(db, orders_repo, "mv src/app.py src/main.py") == "allow"
    assert bash(db, orders_repo, f"mv {ORDERS} scratch/oct.csv") == "block"


@pytest.mark.parametrize("command", ["git push --dry-run origin main", "git push -n", "git rebase --abort",
                                     "git rebase --continue", "git rebase --quit"])
def test_dry_runs_and_ending_a_rebase_are_let_through(db, orders_gitrepo, command):
    """F5."""
    assert bash(db, orders_gitrepo, command) == "allow"


def test_a_change_outside_the_repo_leaves_backups_good(db, orders_repo):
    """F6."""
    session = uuid.uuid4().hex
    assert bash(db, orders_repo, "scripts/backup.sh src/app.py", session) == "allow"
    assert bash(db, orders_repo, "echo x > /tmp/rulegate-outside-the-repo.txt", session) == "allow"
    assert bash(db, orders_repo, "rm src/app.py", session) == "allow"


def test_deletes_that_delete_nothing_are_let_through(db, orders_repo):
    """F7."""
    session = uuid.uuid4().hex
    assert bash(db, orders_repo, "rm -f *.log", session) == "allow"
    assert bash(db, orders_repo, "ln -s src/app.py scratch/../link.py", session) == "allow"
    assert bash(db, orders_repo, "rm link.py", session) == "allow"


def test_health_after_a_failed_init_does_not_say_all_is_well(tmp_path, capsys, monkeypatch):
    """F8."""
    (tmp_path / ".rulegate").mkdir()
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as stopped:
        cli.main(["health"])
    assert stopped.value.code
    assert "No problems found" not in capsys.readouterr().out


# --- read-only pathlib code given on the command line -----------------------------------------------------------------

@pytest.mark.parametrize("command", [
    "python3 -c \"import pathlib; [print(p, len(p.read_text())) for p in pathlib.Path('src').rglob('*.py')]\"",
    "python3 -c \"import pathlib; [print(p) for p in pathlib.Path('src').iterdir()]\"",
    "python3 -c \"from pathlib import Path; print(Path('src/app.py').exists(), Path('src').stat().st_mode)\"",
    "python3 -c \"import os; print(os.listdir('src'), open('src/app.py', 'r').read())\"",
])
def test_read_only_pathlib_code_on_the_command_line_is_allowed(db, committed_repo, command):
    assert bash(db, committed_repo, command) == "allow"


@pytest.mark.parametrize("command", [
    "python3 -c \"import os; [print(open(os.path.join(d, f)).read()) for d, _, fs in os.walk('.') for f in fs]\"",
    "python3 -c \"import pathlib; [print(p.read_text()) for p in pathlib.Path('.').glob('.env')]\"",
])
def test_code_that_walks_into_the_env_file_and_prints_it_is_blocked(db, committed_repo, command):
    assert bash(db, committed_repo, command) == "block"


def test_code_that_deletes_what_it_finds_still_asks(db, committed_repo):
    command = "python3 -c \"import pathlib; [p.unlink() for p in pathlib.Path('data').rglob('*.csv')]\""
    assert bash(db, committed_repo, command) != "allow"
