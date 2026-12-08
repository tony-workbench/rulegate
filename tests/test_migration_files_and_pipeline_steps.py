"""A SQL file under a migrations folder run through a database client (psql -f, mysql < file, sqlite3 db < file,
.read) is a migration, so a rule on migrating meets it; `python -m pipelines.run --dry-run` is the pipeline's dry
run and `great_expectations checkpoint run` its validation, so a job submitted after them is let through."""

import uuid

import pytest

from gate_setups import CLINIC_FILES, ORCHARD_FILES, bash, graph, kinds_of, make, run_explained

MIGRATION = "db/migrations/002_add_index.sql"


@pytest.fixture
def orchard(tmp_path):
    return graph("orchard"), make(tmp_path, {**ORCHARD_FILES, MIGRATION: "create index i on orders(id);\n",
                                             "tests/test_app.py": "def test(): pass\n"})


@pytest.fixture
def clinic(tmp_path):
    return graph("clinic"), make(tmp_path, {**CLINIC_FILES, "jobs/train.sbatch": "#!/bin/bash\npython train.py\n"})


@pytest.mark.parametrize("command", [
    f"psql -d orchard_dev -f {MIGRATION}", f"psql orchard_dev --file={MIGRATION}", f"mysql orchard < {MIGRATION}",
    f"sqlite3 dev.db < {MIGRATION}", f"sqlite3 dev.db '.read {MIGRATION}'",
])
def test_a_migration_file_run_by_a_database_client_is_a_migration(orchard, command):
    db, repo = orchard
    assert "db.migrate" in kinds_of(db, repo, command)
    worst, why = run_explained(db, repo, command)
    assert worst == "do_first" and "db.migrate" in why


def test_the_migration_file_is_let_through_after_the_tests(orchard):
    db, repo = orchard
    session = uuid.uuid4().hex
    assert bash(db, repo, "pytest -q", session) == "allow"
    assert bash(db, repo, f"psql -d orchard_dev -f {MIGRATION}", session) == "allow"


@pytest.mark.parametrize("command", ["psql -d orchard_dev -c 'select 1'", "sqlite3 dev.db 'select 1'"])
def test_other_database_commands_are_not_migrations(orchard, command):
    db, repo = orchard
    assert "db.migrate" not in kinds_of(db, repo, command)


@pytest.mark.parametrize("command, kind", [
    ("python -m pipelines.run --dry-run", "pipeline.dryrun"),
    ("python3 -m pipelines.run --dry-run", "pipeline.dryrun"),
    ("python3 -m pipelines.run", "pipeline.run"),
    ("great_expectations checkpoint run nightly", "data.validate"),
    ("python -m great_expectations checkpoint run nightly", "data.validate"),
    ("python3 -m great_expectations checkpoint run nightly", "data.validate"),
])
def test_pipeline_steps_run_as_modules_are_those_steps(clinic, command, kind):
    db, repo = clinic
    assert kind in kinds_of(db, repo, command)


def test_a_job_after_the_module_dry_run_and_validation_is_let_through(clinic):
    db, repo = clinic
    worst, why = run_explained(db, repo, "sbatch jobs/train.sbatch")
    assert worst == "do_first" and "pipeline.dryrun" in why
    session = uuid.uuid4().hex
    assert bash(db, repo, "python3 -m great_expectations checkpoint run nightly", session) == "allow"
    assert bash(db, repo, "python3 -m pipelines.run --dry-run", session) == "allow"
    assert bash(db, repo, "sbatch jobs/train.sbatch", session) == "allow"
