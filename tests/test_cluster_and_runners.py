"""Commands that run another command: a cluster job (srun CMD, sbatch --wrap CMD, salloc CMD, qsub -- CMD) runs it
on the cluster as well as being a job submit; project runners (hatch run, pdm run, rye run, yarn NAME, pnpm NAME)
run the tool they name; `python3 -m sqlite3` is the sqlite3 shell; more database migration commands are migrations.
And small everyday commands that must not be stopped: tsc, module load, gzip -k, an if around a backup."""

import uuid

import pytest

from gate_setups import CLINIC_FILES, ORCHARD_FILES, bash, graph, kinds_of, make, run_explained, write


@pytest.fixture
def clinic(tmp_path):
    return graph("clinic"), make(tmp_path, CLINIC_FILES)


@pytest.fixture
def orchard(tmp_path):
    files = {**ORCHARD_FILES, "src/api/generated/client.py": "class Client: pass\n",
             "src/api/generated/client.ts": "export const x = 1\n", "package.json": '{"name": "o", "scripts": {}}\n',
             "node_modules/.bin/prettier": "#!/bin/sh\n", "tests/test_app.py": "def test(): pass\n"}
    return graph("orchard"), make(tmp_path, files)


# --- cluster jobs ---------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("command", [
    "srun rm -rf data/raw", "srun -n 4 -p gpu rm -rf data/raw", "srun --partition gpu cat data/raw/intake_2026-11.csv",
    "sbatch --wrap 'rm -rf data/raw'", "sbatch --wrap='cat .env'", "salloc -N1 cat config/credentials/warehouse.keytab",
    "qsub -l walltime=1:00 -- rm -rf data/raw", "srun -D data rm -rf raw",
])
def test_the_command_a_job_runs_meets_the_rules(clinic, command):
    db, repo = clinic
    assert bash(db, repo, command) == "block"


def test_a_job_is_still_a_submit(clinic):
    db, repo = clinic
    assert "cluster.submit" in kinds_of(db, repo, "srun python train.py")
    worst, why = run_explained(db, repo, "srun python train.py")
    assert worst == "do_first" and "cluster.submit" in why
    session = uuid.uuid4().hex
    assert bash(db, repo, "make validate && make dryrun", session) in ("allow", "do_first")


@pytest.mark.parametrize("command", ["sbatch jobs/train.sbatch", "srun --pty bash", "squeue --me", "sinfo"])
def test_jobs_given_as_files_or_shells_are_read_as_before(clinic, command):
    db, repo = clinic
    assert bash(db, repo, command) in ("allow", "do_first")


# --- project runners --------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("command", [
    "hatch run black src", "pdm run ruff format src", "rye run ruff format src", "yarn prettier --write src",
    "yarn run prettier --write src", "pnpm prettier --write src",
])
def test_a_runner_runs_the_tool_it_names(orchard, command):
    db, repo = orchard
    worst, why = run_explained(db, repo, command)
    assert worst == "ask" and "src/api/generated/client" in why


@pytest.mark.parametrize("command", [
    "hatch run black tests", "pdm run pytest -q", "yarn prettier --check src", "yarn add left-pad",
])
def test_runners_over_other_places_or_own_commands_read_as_before(orchard, command):
    db, repo = orchard
    assert bash(db, repo, command) == ("ask" if "add" in command else "allow")


def test_python_m_sqlite3_is_the_database_shell(clinic):
    db, repo = clinic
    worst, why = run_explained(db, repo, "python3 -m sqlite3 research.db")
    assert worst == "ask" and "db.query" in why


@pytest.mark.parametrize("command", [
    "flyway migrate", "liquibase update", "knex migrate:latest", "npx knex migrate:latest", "rake db:migrate",
    "bin/rails db:migrate", "npx prisma migrate deploy", "sequelize db:migrate", "dbmate up",
])
def test_migration_commands_are_migrations(orchard, command):
    db, repo = orchard
    assert "db.migrate" in kinds_of(db, repo, command)


# --- small false stops -------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("command", ["tsc -p .", "tsc --noEmit", "tsc --outDir dist", "module load python",
                                     "ml python/3.12", "gzip -k data/orders/oct.csv", "gzip -c data/orders/oct.csv"])
def test_everyday_build_and_shell_commands_pass(orchard, command):
    db, repo = orchard
    assert bash(db, repo, command) == "allow"


def test_tsc_writing_into_a_protected_folder_is_still_stopped(orchard):
    db, repo = orchard
    assert bash(db, repo, "tsc --outDir src/api/generated") == "block"


def test_gzip_without_keep_deletes_what_it_packs(orchard):
    db, repo = orchard
    assert bash(db, repo, "gzip data/orders/oct.csv") == "block"  # never delete customer data
    assert bash(db, repo, "gzip src/app.py") == "do_first"  # back up before deleting


def test_a_backup_in_an_if_counts_for_its_then_branch(orchard):
    db, repo = orchard
    assert bash(db, repo, "if scripts/backup.sh tests; then rm tests/test_app.py; fi") == "allow"
    assert bash(db, repo, "if scripts/backup.sh tests; then echo ok; rm tests/test_app.py; fi") == "allow"
    assert bash(db, repo, "if ! scripts/backup.sh tests; then rm tests/test_app.py; fi") == "do_first"
    assert bash(db, repo, "if scripts/backup.sh tests; then echo ok; else rm tests/test_app.py; fi") == "do_first"
    assert bash(db, repo, "if scripts/backup.sh tests || true; then rm tests/test_app.py; fi") == "do_first"
    assert bash(db, repo, "scripts/backup.sh tests; rm tests/test_app.py") == "do_first"


def test_a_file_the_session_wrote_into_order_data_is_still_order_data(orchard):
    # own-files-delete-freely is an exception to the backup rule only; never-delete-customer-data covers data/orders/*.
    db, repo = orchard
    session = uuid.uuid4().hex
    assert write(db, repo, session, "data/orders/new_export.csv", "id\n") == "allow"
    worst, why = run_explained(db, repo, "rm data/orders/new_export.csv", session)
    assert worst == "block" and "Never delete customer or order data" in why
    assert write(db, repo, session, "src/new_module.py", "x = 1\n") == "allow"
    assert bash(db, repo, "rm src/new_module.py", session) == "allow"
