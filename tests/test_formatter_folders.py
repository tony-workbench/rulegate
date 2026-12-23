"""A formatter run over a folder writes only the file types it formats (black, ruff format, isort, autopep8, yapf:
.py; prettier: its own list, .md among them; gofmt: .go; rustfmt: .rs). When it would reach files a rule keeps,
the answer gives a ready command that leaves those folders out."""

import pytest

from gate_setups import ORCHARD_FILES, bash, graph, kinds_and_targets, make, run_explained

FILES = {**ORCHARD_FILES, "src/api/generated/client.py": "class Client: pass\n",
         "db/migrations/001_init.sql": "CREATE TABLE t(id int);\n", "db/migrations/AGENTS.md": "- rules\n",
         "AGENTS.md": "- rules\n"}


@pytest.fixture
def orchard(tmp_path):
    return graph("orchard"), make(tmp_path, FILES)


@pytest.mark.parametrize("command, ready", [
    ("black .", "black . --extend-exclude src/api/generated"),
    ("python -m black .", "black . --extend-exclude src/api/generated"),
    ("ruff format .", "ruff format . --extend-exclude src/api/generated"),
    ("ruff check --fix .", "ruff check --fix . --extend-exclude src/api/generated"),
    ("isort .", "isort . --skip-glob 'src/api/generated/**'"),
    ("autopep8 -i -r .", "autopep8 -i -r . --exclude 'src/api/generated/*'"),
    ("prettier --write .", "prettier --write . '!db/migrations/**'"),
])
def test_the_answer_gives_a_command_that_leaves_the_kept_folder_out(orchard, command, ready):
    db, repo = orchard
    worst, text = run_explained(db, repo, command)
    assert worst == "ask", text
    assert f"`{ready}`" in text


def test_python_formatters_never_count_markdown(orchard):
    db, repo = orchard
    for command in ["black .", "ruff format .", "isort .", "autopep8 -i -r ."]:
        targets = [t for k, t in kinds_and_targets(db, repo, command) if k == "file.write"]
        assert not [t for t in targets if t.endswith(".md")], (command, targets)
        assert "src/api/generated/client.py" in targets, (command, targets)


def test_prettier_counts_markdown_but_not_python(orchard):
    db, repo = orchard
    targets = [t for k, t in kinds_and_targets(db, repo, "prettier --write .") if k == "file.write"]
    assert "db/migrations/AGENTS.md" in targets
    assert not [t for t in targets if t.endswith(".py")]


@pytest.mark.parametrize("ready", [
    "black . --extend-exclude src/api/generated", "black . --extend-exclude='src/api/generated|db/migrations'",
    "ruff format . --extend-exclude src/api/generated", "ruff check --fix . --extend-exclude=src/api/generated,db",
    "isort . --skip-glob 'src/api/generated/**'", "isort . --skip generated",
    "autopep8 -i -r . --exclude 'src/api/generated/*'", "prettier --write . '!db/migrations/**'",
])
def test_the_ready_command_is_allowed(orchard, ready):
    db, repo = orchard
    assert bash(db, repo, ready) == "allow"


def test_leaving_out_another_folder_still_asks(orchard):
    db, repo = orchard
    assert bash(db, repo, "black . --extend-exclude docs") == "ask"
    assert bash(db, repo, "prettier --write . '!docs/**'") == "ask"


def test_autopep8_and_yapf_in_place_write_python_files(orchard):
    db, repo = orchard
    assert bash(db, repo, "autopep8 -i src/api/generated/client.py") == "block"
    assert bash(db, repo, "yapf -i src/api/generated/client.py") == "block"
    assert bash(db, repo, "autopep8 --diff src/api/generated/client.py") == "allow"
