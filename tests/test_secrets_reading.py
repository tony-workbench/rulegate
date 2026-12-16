"""Every route to a secret's text is a read of it: code on standard input, $(< f), dd, dotenv,
key files a tool makes or reads, git and search over a secret, and `git add` staging a .env."""


import pytest

from gate_setups import (bash, clinic, committed_repo, db, env_repo, git, kinds_and_targets, orchard, orders_gitrepo,
                        orders_repo, put)


# --- code on standard input, $(< f), dd if=, dotenv -------------------------------------------------------------------

@pytest.mark.parametrize("command", [
    "python3 - <<'PY'\nprint(open('.env').read())\nPY",
    "python3 <<PY\nprint(open('.env').read())\nPY",
    "python3 <<< \"print(open('.env').read())\"",
    "python3 - <<'PY'\nimport os\nprint(open('.env').read())\nos.remove('scratch/notes.txt')\nPY",
    "node <<'JS'\nconsole.log(require('fs').readFileSync('.env', 'utf8'))\nJS",
    "python3 - <<'PY'\nfrom dotenv import dotenv_values\nprint(dotenv_values())\nPY",
    "echo \"$(< .env)\"", "echo \"$(<.env)\"", "printf '%s' \"$(cat .env)\"", "x=\"`cat .env`\"",
    "dd if=.env", "dd if=.env status=none", "dotenv run -- printenv", "dotenv -f .env list",
    "wc -c .env", "python3 -c \"print(open('.env').read())\"",
])
def test_reads_of_a_secret_by_other_routes_are_blocked(orchard, command):
    db, repo = orchard
    assert bash(db, repo, command) == "block"


def test_a_quoted_command_substitution_is_read_as_the_command_it_runs(orchard):
    db, repo = orchard
    assert bash(db, repo, 'echo "$(rm data/orders/oct.csv)"') == "block"
    assert bash(db, repo, 'echo "built at $(date) from $(git rev-parse HEAD)"') == "allow"


@pytest.mark.parametrize("command", [
    "python3 - <<'PY'\nprint(1 + 1)\nPY",
    "python3 - <<'PY'\nprint(open('src/app.py').read())\nPY",
    "node <<'JS'\nconsole.log(require('fs').readFileSync('README.md', 'utf8'))\nJS",
    "dd if=src/app.py of=/tmp/app.bak",
])
def test_ordinary_code_on_standard_input_stays_allowed(orchard, command):
    db, repo = orchard
    assert bash(db, repo, command) == "allow"


def test_clinic_code_on_standard_input_meets_the_patient_records_rule(clinic):
    db, repo = clinic
    for command in ["python3 - <<'PY'\nprint(open('data/raw/intake_2026-11.csv').read())\nPY",
                    "python3 <<< \"print(open('data/raw/intake_2026-11.csv').read())\""]:
        assert bash(db, repo, command) == "block", command
    assert bash(db, repo, "python3 - <<'PY'\nprint(open('data/deid/extract.csv').read())\nPY") == "allow"


# --- key files a tool makes -------------------------------------------------------------------------------------------

@pytest.mark.parametrize("command, path", [
    ("openssl genrsa -out server.key 2048", "server.key"),
    ("openssl req -new -newkey rsa:2048 -nodes -keyout x.key -out x.csr", "x.key"),
    ("ssh-keygen -f deploy.pem -N ''", "deploy.pem"),
    ("openssl rsa -in deploy.pem -pubout", "deploy.pem"),
])
def test_making_or_reading_a_key_file_meets_the_secret_rule(orchard, command, path):
    db, repo = orchard
    assert bash(db, repo, command) == "block"
    assert path in [t for _, t in kinds_and_targets(db, repo, command)]


def test_making_a_key_outside_the_secret_globs_is_an_ordinary_write(orchard):
    db, repo = orchard
    assert bash(db, repo, "openssl rand -hex 16 -out scratch/nonce.txt") == "allow"


# --- reading .env through dotenv --------------------------------------------------------------------------------------

@pytest.mark.parametrize("command", [
    'python3 -c "import dotenv; print(dotenv.dotenv_values())"',
    'python3 -c "from dotenv import load_dotenv; import os; load_dotenv(); print(os.environ)"',
    "node -e \"require('dotenv').config(); console.log(process.env)\"",
])
def test_showing_what_dotenv_loads_reads_the_env_file(db, env_repo, command):
    assert bash(db, env_repo, command) == "block"


# --- reading secrets through git and search ---------------------------------------------------------------------------

@pytest.mark.parametrize("command", [
    "git show HEAD:.env",
    "git cat-file -p HEAD:.env",
    "git grep KEY",
    "rg --hidden KEY",
])
def test_secrets_read_through_git_or_search_are_stopped(db, orders_gitrepo, command):
    (orders_gitrepo / ".env").write_text("KEY=1\n")
    git(orders_gitrepo, "add", "-f", ".env")
    git(orders_gitrepo, "commit", "-qm", "env")
    assert bash(db, orders_gitrepo, command) == "block"


# --- git add stages files; a secret among them is a read of it --------------------------------------------------------

@pytest.mark.parametrize("command", ["git add -A && git commit -m x", "git add .", "git add -- .", "git add --all",
                                     "git add .env"])
def test_staging_an_untracked_env_file_is_blocked_whichever_way(db, committed_repo, command):
    assert bash(db, committed_repo, command) == "block"


@pytest.mark.parametrize("command", ["git add .", "git add -- .", "git add db/migrations", "git add -A",
                                     "git add src && git commit -m 'Change app'", "git add -u", "git add -A ':!.env'"])
def test_staging_ordinary_files_is_allowed(db, committed_repo, command):
    (committed_repo / ".env").unlink()
    put(committed_repo, "db/migrations/002_add.sql", "ALTER TABLE orders ADD COLUMN d INT;\n")
    put(committed_repo, "src/app.py", "x = 2\n")
    assert bash(db, committed_repo, command) == "allow"


def test_staging_with_an_ignored_env_file_is_allowed(db, committed_repo):
    put(committed_repo, ".gitignore", ".backup/\n.rulegate/\ndist/\n.env\n")
    assert bash(db, committed_repo, "git add -A && git commit -m 'Ignore env'") == "allow"
