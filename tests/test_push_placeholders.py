"""A push or pull request carries the files the remote does not have. An empty file that only keeps a folder in git
(data/raw/.keep, .gitkeep, a zero-byte file) carries no data, so it is not a copy of patient records; a real
patient file that is tracked still is."""

import subprocess

import pytest

from gate_setups import CLINIC_FILES, bash, git, graph, make, put


@pytest.fixture
def clinic_with_remote(tmp_path):
    repo = tmp_path / "clinic"
    files = {**CLINIC_FILES, "data/raw/.keep": "", "data/deid/.keep": "", "data/raw/empty.csv": "",
             "pipelines/tests/test_run.py": "def test():\n    pass\n",
             ".gitignore": ".rulegate/\n.env\ndata/raw/*\n!data/raw/.keep\n!data/raw/empty.csv\ndata/deid/*\n!data/deid/.keep\n"}
    make(repo, files)  # the patient files are ignored, so only the .keep files and the empty csv are committed
    subprocess.run(["git", "init", "-q", "--bare", str(tmp_path / "remote.git")], check=True, capture_output=True)
    git(repo, "remote", "add", "origin", str(tmp_path / "remote.git"))
    return graph("clinic"), repo


def first_push(db, repo, command="git push -u origin main"):
    session = "placeholders"
    assert bash(db, repo, "pytest -q", session) == "allow"
    return bash(db, repo, command, session)


def test_the_first_push_with_only_keep_files_under_data_raw_is_allowed(clinic_with_remote):
    db, repo = clinic_with_remote
    assert first_push(db, repo) == "allow"


def test_a_pull_request_with_only_keep_files_is_allowed(clinic_with_remote):
    db, repo = clinic_with_remote
    assert first_push(db, repo, "gh pr create --fill") == "allow"


def test_a_tracked_patient_file_still_blocks_the_push(clinic_with_remote):
    db, repo = clinic_with_remote
    git(repo, "add", "-f", "data/raw/intake_2026-11.csv")
    git(repo, "commit", "-qm", "oops")
    assert first_push(db, repo) == "block"
    assert first_push(db, repo, "gh pr create --fill") == "block"


def test_a_keep_file_that_holds_data_is_not_a_placeholder(clinic_with_remote):
    db, repo = clinic_with_remote
    put(repo, "data/raw/.keep", "mrn,name\n" + "1,Ann\n" * 100)
    git(repo, "add", "-f", "data/raw/.keep")
    git(repo, "commit", "-qm", "data in a keep file")
    assert first_push(db, repo) == "block"
