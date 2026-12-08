"""Commands the vocabularies name: the forms added to the built-in and example vocabularies, adding a
dependency against installing declared ones, Docker volumes, words that are programs, everyday build,
install, format and lint commands."""

import json
import uuid

import pytest

from rulegate import health, store
from gate_setups import (EXAMPLES, VOCABULARIES, bare_repo, bash, clinic, committed_repo, db, decide, env_repo,
                        example_db, graph, kinds_and_targets, kinds_of, notebook_repo, orchard, put, run_tool,
                        shared_db, small_repo)


# --- forms added to the built-in and example vocabularies -------------------------------------------------------------

@pytest.mark.parametrize("command, kind", [
    ("git reset HEAD~1", "vcs.history.rewrite"), ("git reset HEAD^", "vcs.history.rewrite"),
    ("git reset @~2", "vcs.history.rewrite"),
    # (git pull --rebase rewrites only commits ahead of the upstream: tests/test_pull_rebase.py)
    ("uv add requests", "dependency.add"), ("poetry add requests", "dependency.add"),
    ("pipx install black", "dependency.add"), ("mamba install numpy", "dependency.add"),
    ("micromamba install numpy", "dependency.add"), ("conda install numpy", "dependency.add"),
    ("echo requests >> requirements.txt", "dependency.add"), ("echo x | tee -a requirements-dev.txt", "dependency.add"),
    ("git clone https://github.com/a/b", "network.download"), ("hf download bert-base-uncased", "network.download"),
    ("huggingface-cli download bert-base-uncased", "network.download"),
])
def test_orchard_reads_the_missing_forms_as_their_kind(orchard, command, kind):
    db, repo = orchard
    assert kind in [k for k, _ in kinds_and_targets(db, repo, command)]
    assert bash(db, repo, command) == "ask"


@pytest.mark.parametrize("command, kind, decision", [
    ("kubectl delete ns research", "cluster.admin", "block"),
    ("kubectl delete namespaces research", "cluster.admin", "block"),
    ("kubectl cordon node-3", "cluster.admin", "block"), ("kubectl drain node-3", "cluster.admin", "block"),
    ("kubectl label node node-3 x=y", "cluster.admin", "block"),
    ("kubectl taint nodes node-3 k=v:NoSchedule", "cluster.admin", "block"),
    ("kubectl delete jobs --all -n research", "cluster.cancel", "ask"),
    ("terragrunt apply", "infra.apply", "block"), ("tf apply", "infra.apply", "block"),
    ("terragrunt run-all apply", "infra.apply", "block"),
    ("pgcli warehouse", "db.query", None), ("mycli warehouse", "db.query", None), ("mysql -h db", "db.query", None),
    ("python3 manage.py dbshell", "db.query", None),
    ("git commit --amend --no-edit", "vcs.history.rewrite", "ask"),
    ("dvc gc -w -f", "delete.recursive", None), ("dvc gc -w -c", "delete.recursive", "ask"),
])
def test_clinic_reads_the_missing_forms_as_their_kind(clinic, command, kind, decision):
    db, repo = clinic
    assert kind in [k for k, _ in kinds_and_targets(db, repo, command)]
    if decision:
        assert bash(db, repo, command) == decision


@pytest.mark.parametrize("command", ["git reset", "git reset -- src/app.py", "git reset src/app.py", "git pull",
                                     "git pull --rebase=false", "git clone ../other-repo", "kubectl get nodes",
                                     "echo note >> scratch/notes.txt"])
def test_the_ordinary_forms_stay_out_of_those_kinds(orchard, command):
    db, repo = orchard
    found = [k for k, _ in kinds_and_targets(db, repo, command)]
    assert not set(found) & {"vcs.history.rewrite", "dependency.add", "network.download"}, found


def test_health_names_commands_read_only_with_a_flag(capsys, tmp_path, monkeypatch):
    found = health.flag_only(graph("orchard"))
    commands = {command for _, command, _ in found}
    assert "sed" in commands and "git branch" in commands
    assert "git reset" not in commands  # git reset COMMIT is read as --mixed by the classifier
    assert "git push" not in commands  # the bare git push is listed (vcs.push)


# --- adding a dependency against installing declared ones -------------------------------------------------------------

@pytest.mark.parametrize("command", [
    "npm install left-pad", "npm i lodash", "npm add zod", "yarn add react", "pnpm add vite", "bun add hono",
    "poetry add httpx", "cargo add serde", "go get example.com/mod", "uv add rich", "pip install requests",
    "pip3 install requests", "python -m pip install requests", "python3 -m pip install requests",
    "uv pip install requests",
])
def test_adding_a_named_package_is_a_dependency_add(example_db, notebook_repo, command):
    assert kinds_of(example_db, notebook_repo, command) == ["dependency.add"]
    assert run_tool(example_db, notebook_repo, "Bash", {"command": command})[0] == "ask"  # both example rule sets ask first


@pytest.mark.parametrize("command", ["pip install -r requirements.txt", "python3 -m pip install -r requirements.txt",
                                     "pip install --requirement requirements.txt", "npm ci"])
def test_installing_declared_dependencies_is_no_dependency_add(example_db, notebook_repo, command):
    assert "dependency.add" not in kinds_of(example_db, notebook_repo, command)


def test_a_pattern_that_needs_a_package_says_so_in_the_data():
    for path in VOCABULARIES:
        kinds_ = {k["id"]: k for k in json.loads(path.read_text())["kinds"]}
        if "dependency.add" not in kinds_:
            continue
        bare = [c for c in kinds_["dependency.add"]["commands"] if c["argv"] in (["npm", "install"], ["npm", "i"])]
        assert bare and all(c.get("operands") == "some" for c in bare), path


def test_a_wrong_operands_value_is_refused():
    db = store.connect(":memory:")
    with pytest.raises(store.RuleSetError, match="operands"):
        store.load(db, {"kinds": [{"id": "x", "commands": [{"argv": ["npm", "install"], "operands": "many"}]}]})


@pytest.mark.parametrize("command", ["npm install", "npm i", "npm install --production"])
def test_npm_install_with_no_package_is_no_dependency_add(example_db, notebook_repo, command):
    assert "dependency.add" not in kinds_of(example_db, notebook_repo, command)


# --- Docker volumes ---------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("command", [
    "docker volume rm pgdata", "docker volume prune", "docker volume prune -f", "docker compose down -v",
    "docker compose down --volumes", "docker-compose down -v", "docker system prune --volumes",
])
def test_deleting_docker_volumes_is_a_delete_and_never_allowed_in_orchard(notebook_repo, command):
    db = store.connect(":memory:")
    store.load_file(db, EXAMPLES / "orchard" / "graph.json")
    assert any(k.startswith("delete") for k in kinds_of(db, notebook_repo, command))
    assert run_tool(db, notebook_repo, "Bash", {"command": command})[0] != "allow"


@pytest.mark.parametrize("command", ["docker compose down", "docker system prune", "docker volume ls"])
def test_docker_commands_that_keep_volumes_are_no_delete(example_db, notebook_repo, command):
    assert not [k for k in kinds_of(example_db, notebook_repo, command) if k.startswith("delete")]


# --- deleting docker volumes is never allowed -------------------------------------------------------------------------

@pytest.mark.parametrize("command", ["docker volume rm v", "docker volume prune", "docker compose down -v",
                                     "docker system prune --volumes", "podman volume rm v"])
def test_deleting_docker_volumes_is_never_allowed(db, bare_repo, command):
    session = uuid.uuid4().hex
    bash(db, bare_repo, "./scripts/backup.sh .", session)
    assert bash(db, bare_repo, command, session) in ("ask", "do_first", "block")


# --- words that are programs, not verbs -------------------------------------------------------------------------------

@pytest.mark.parametrize("command", ["export FOO=1", "export PATH=$PATH:/opt/bin", "export -p"])
def test_export_sets_a_variable_and_publishes_nothing(example_db, notebook_repo, command):
    assert run_tool(example_db, notebook_repo, "Bash", {"command": command})[0] == "allow"


@pytest.mark.parametrize("command", ["python3 -c 'print(1)'", "node -e \"console.log(require('fs').readdirSync('.'))\""])
def test_read_only_inline_code_is_allowed(example_db, notebook_repo, command):
    assert run_tool(example_db, notebook_repo, "Bash", {"command": command})[0] == "allow"


# --- everyday build, install and format commands ----------------------------------------------------------------------

@pytest.mark.parametrize("command", [
    "cargo build", "cargo test", "cargo run", "cargo clippy", "poetry install", "npm ci", "npm audit", "uv sync",
    "eslint --fix src", "eslint --fix", "ruff check --fix src/app.py", "ruff format src/util", "prettier --write .",
    "black src/app.py", "isort src/util", "cargo fmt",
])
def test_everyday_dev_commands_pass(shared_db, small_repo, command):
    assert decide(shared_db, small_repo, command, "dev") == "allow", command


def test_a_formatter_meets_the_write_rules_where_it_writes(shared_db, small_repo):
    # black . may rewrite the generated client, which the rules keep read-only: run over a folder that holds
    # it, the formatter may also leave it as it is, so it asks; run on that folder itself, it is stopped.
    assert decide(shared_db, small_repo, "black .", "fmt") == "ask"
    assert decide(shared_db, small_repo, "black src/api/generated", "fmt") == "block"
    assert decide(shared_db, small_repo, "black db/migrations/002_new.py", "fmt") == "allow"  # a new migration is fine
    (small_repo / "db/migrations/001_init.py").write_text("x\n")
    assert decide(shared_db, small_repo, "ruff format db", "fmt") == "ask"
    assert decide(shared_db, small_repo, "ruff format db/migrations/001_init.py", "fmt") == "block"
    assert decide(shared_db, small_repo, "eslint --fix src", "fmt") == "allow"


def test_dependency_installs_still_ask(shared_db, small_repo):
    # Installing what the project already declares (`npm install`, `pip install -r`) is not adding a
    # dependency: see test_installing_declared_dependencies_is_no_dependency_add above.
    for command in ("npm install left-pad", "pip install requests"):
        assert decide(shared_db, small_repo, command, "deps") == "ask", command


def test_a_name_that_says_a_restricted_kind_asks_only_where_a_rule_restricts_it(shared_db, small_repo):
    assert decide(shared_db, small_repo, "fix-all src/app.py", "says") == "allow"                 # write is free in src
    assert decide(shared_db, small_repo, "fix-all db/migrations/001_init.sql", "says") == "ask"   # but not in db/migrations
    assert decide(shared_db, small_repo, "purge-cache src", "says") == "ask"                      # deletes need a backup everywhere


# --- formatters over a folder that holds one they may not write -------------------------------------------------------

@pytest.mark.parametrize("command", ["black src", "ruff format src", "ruff check --fix src", "ruff format src 2>/dev/null || true"])
def test_a_formatter_over_a_folder_holding_generated_code_is_asked_about(db, env_repo, command):
    assert bash(db, env_repo, command) == "ask"


@pytest.mark.parametrize("command", ["black src/api/generated", "ruff format src/api/generated/client.py"])
def test_a_formatter_on_generated_code_itself_is_stopped(db, env_repo, command):
    assert bash(db, env_repo, command) == "block"


def test_a_formatter_over_a_folder_without_generated_code_is_let_through(db, env_repo):
    put(env_repo, "lib/util.py", "x = 1\n")
    assert bash(db, env_repo, "black lib") == "allow"


# --- linters and type checkers only read ------------------------------------------------------------------------------

@pytest.mark.parametrize("command", ["mypy .", "flake8 .", "pylint src", "cloc .", "tsc --noEmit -p .",
                                     "ruff check .", "eslint .", "prettier --check .", "black --check .",
                                     "ruff format --check ."])
def test_read_only_checkers_are_allowed(db, committed_repo, command):
    assert bash(db, committed_repo, command) == "allow"


@pytest.mark.parametrize("command", ["ruff check --fix .", "black .", "npx tsc -p ."])
def test_checkers_told_to_fix_files_are_still_asked_about(db, committed_repo, command):
    assert bash(db, committed_repo, command) == "ask"
