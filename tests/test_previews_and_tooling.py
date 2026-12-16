"""Small false stops: upgrading the installer itself, previews (pip install --dry-run, terraform plan -destroy),
the code generator regenerating the client a rule says to regenerate, and logs written to the file `mktemp` makes
(a named file in /tmp is still outside the repository). Also `jupyter execute`, which runs a notebook as nbconvert --execute does."""

import pytest

from gate_setups import CLINIC_FILES, ORCHARD_FILES, bash, graph, make

CLINIC = {**CLINIC_FILES, "pipelines/ingest/run.py": "print('run')\n", "notebooks/mine.ipynb": '{"cells": []}\n',
          "notebooks/shared/cohort.ipynb": '{"cells": []}\n'}
ORCHARD = {**ORCHARD_FILES, "src/api/generated/client.py": "class Client: pass\n", "src/api/schema.yaml": "openapi: 3.0.0\n",
           "db/migrations/001_init.sql": "CREATE TABLE t(id int);\n"}


@pytest.fixture
def clinic(tmp_path):
    return graph("clinic"), make(tmp_path / "clinic", CLINIC)


@pytest.fixture
def orchard(tmp_path):
    return graph("orchard"), make(tmp_path / "orchard", ORCHARD)


@pytest.mark.parametrize("command", [
    "pip install -U pip", "pip install --upgrade pip setuptools wheel", "python -m pip install --upgrade pip setuptools wheel",
    "python3 -m pip install -U pip", "uv pip install -U pip", "pip install --dry-run requests",
    "pip install --dry-run -r requirements.txt",
])
def test_tooling_upgrades_and_dry_runs_add_no_dependency(clinic, command):
    db, repo = clinic
    assert bash(db, repo, command) == "allow"


@pytest.mark.parametrize("command", ["pip install -U pip requests", "pip install torch", "python -m pip install pandas"])
def test_a_real_dependency_still_asks(clinic, command):
    db, repo = clinic
    assert bash(db, repo, command) == "ask"


@pytest.mark.parametrize("example", ["orchard", "clinic"])
@pytest.mark.parametrize("command", ["terraform plan -destroy", "terraform plan -destroy -out=x", "tofu plan -destroy"])
def test_a_plan_is_a_preview(tmp_path, example, command):
    db, repo = graph(example), make(tmp_path, ORCHARD if example == "orchard" else CLINIC)
    assert bash(db, repo, command) == "allow"


def test_terraform_destroy_itself_is_still_blocked_in_clinic(clinic):
    db, repo = clinic
    assert bash(db, repo, "terraform destroy") == "block"


@pytest.mark.parametrize("command", [
    "openapi-generator-cli generate -i src/api/schema.yaml -g python -o src/api/generated",
    "openapi-generator generate -i src/api/schema.yaml -g python --output=src/api/generated",
    "openapi-python-client generate --path src/api/schema.yaml --output-path src/api/generated --overwrite",
    "datamodel-codegen --input src/api/schema.yaml --output src/api/generated/models.py",
    "npx @openapitools/openapi-generator-cli generate -i src/api/schema.yaml -g python -o src/api/generated",
])
def test_regenerating_the_client_is_what_the_rule_asks_for(orchard, command):
    db, repo = orchard
    expected = "ask" if command.startswith("npx") else "allow"  # npx fetches the generator: a download
    assert bash(db, repo, command) == expected


@pytest.mark.parametrize("command", [
    "black src/api/generated/client.py", "echo x > src/api/generated/client.py",
    "openapi-generator-cli generate -i src/api/schema.yaml -g python -o db/migrations",
])
def test_hand_edits_and_generating_into_other_kept_folders_stay_blocked(orchard, command):
    db, repo = orchard
    assert bash(db, repo, command) == "block"


def test_a_generator_writing_into_a_frozen_folder_is_still_blocked(clinic):
    db, repo = clinic
    assert bash(db, repo, "openapi-generator-cli generate -i x.yaml -g python -o pipelines/ingest/hl7") == "block"


@pytest.mark.parametrize("command", [
    "python pipelines/ingest/run.py > /tmp/rulegate-test-run.log 2>&1",
    "mkdir -p /tmp/rulegate-clinic-scratch && cp data/deid/extract.csv /tmp/rulegate-clinic-scratch/",
    "echo x > /var/tmp/rulegate-note.txt",
])
def test_writing_a_named_file_in_the_temporary_folder_is_outside_the_repository(clinic, command):
    """Clinic says "Ask before writing or deleting anything outside this repository"; /tmp is outside it,
    and other programs on the machine can read what is left there."""
    db, repo = clinic
    assert bash(db, repo, command) == "ask"


@pytest.mark.parametrize("command", [
    "d=$(mktemp -d) && python pipelines/ingest/run.py > $d/run.log 2>&1",
    "python pipelines/ingest/run.py > $(mktemp) 2>&1",
])
def test_the_fresh_file_mktemp_makes_is_throwaway(clinic, command):
    db, repo = clinic
    assert bash(db, repo, command) == "allow"


@pytest.mark.parametrize("command", ["echo hi > ../sibling.txt", "echo x > ~/.zshrc-rulegate-test"])
def test_writing_next_to_the_repo_or_in_home_still_asks(clinic, command):
    db, repo = clinic
    assert bash(db, repo, command) == "ask"


def test_deleting_a_temporary_folder_the_session_did_not_make_still_asks(clinic):
    import shutil
    import tempfile
    db, repo = clinic
    folder = tempfile.mkdtemp(prefix="rulegate-not-ours-")
    try:
        (__import__("pathlib").Path(folder) / "f.txt").write_text("x\n")
        assert bash(db, repo, f"rm -rf {folder}") == "ask"
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def test_patient_records_copied_to_tmp_are_still_blocked(clinic):
    db, repo = clinic
    assert bash(db, repo, "cp data/raw/intake_2026-11.csv /tmp/x.csv") == "block"


def test_jupyter_execute_runs_the_notebook_as_nbconvert_does(clinic):
    db, repo = clinic
    for notebook in ["notebooks/mine.ipynb", "notebooks/shared/cohort.ipynb"]:
        assert bash(db, repo, f"jupyter execute {notebook}") == \
            bash(db, repo, f"jupyter nbconvert --execute --to notebook {notebook}") == "ask"
