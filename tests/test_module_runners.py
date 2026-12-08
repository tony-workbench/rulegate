"""A tool run as a Python module or through a runner (`python -m black`, `uv run python -m black`, `poetry run
black`, `uvx black`, `pipx run black`) is read exactly as the tool itself, so its rules hold the same way."""

import pytest

from rulegate import classify
from gate_setups import CLINIC_FILES, ORCHARD_FILES, bash, graph, kinds_and_targets, make, put

CLINIC_EXTRA = {"pipelines/ingest/hl7/parser.py": "def parse(m):\n    return m\n",
                "notebooks/mine.ipynb": '{"cells": []}\n'}
ORCHARD_EXTRA = {"src/api/generated/client.py": "class Client: pass\n", "src/api/schema.yaml": "openapi: 3.0.0\n",
                 "db/migrations/001_init.sql": "CREATE TABLE t(id int);\n"}


@pytest.fixture
def clinic(tmp_path):
    return graph("clinic"), make(tmp_path, {**CLINIC_FILES, **CLINIC_EXTRA})


@pytest.fixture
def orchard(tmp_path):
    return graph("orchard"), make(tmp_path, {**ORCHARD_FILES, **ORCHARD_EXTRA})


@pytest.mark.parametrize("module_form", [
    "python -m {tool}", "python3 -m {tool}", "python3.12 -m {tool}", "python -u -m {tool}", "python -W ignore -m {tool}",
    "uv run python -m {tool}", "uv run {tool}", "poetry run {tool}", "poetry run python -m {tool}",
])
@pytest.mark.parametrize("tool, args", [
    ("black", "pipelines/ingest/hl7/parser.py"), ("ruff", "format pipelines/ingest/hl7/parser.py"),
    ("isort", "pipelines/ingest/hl7/parser.py"), ("autopep8", "-i pipelines/ingest/hl7/parser.py"),
    ("yapf", "-i pipelines/ingest/hl7/parser.py"),
])
def test_a_module_form_decides_as_the_tool_itself(clinic, module_form, tool, args):
    db, repo = clinic
    bare = bash(db, repo, f"{tool} {args}")
    assert bare == "block"  # the HL7 parser is frozen
    assert bash(db, repo, f"{module_form.format(tool=tool)} {args}") == bare


@pytest.mark.parametrize("command", [
    "python -m black src/api/generated/client.py", "python3 -m ruff check --fix src/api/generated",
    "python -m isort db/migrations", "python -m autopep8 -i -r src/api/generated", "uv run python -m black src/api/generated",
])
def test_module_forms_meet_orchards_folders(orchard, command):
    db, repo = orchard
    assert bash(db, repo, command) == "block"


@pytest.mark.parametrize("command", ["python -m black .", "python -m ruff format ."])
def test_a_module_form_over_the_whole_repo_asks_as_the_tool_does(orchard, command):
    db, repo = orchard
    assert bash(db, repo, command) == bash(db, repo, command.replace("python -m ", "")) == "ask"


def test_read_only_module_forms_stay_allowed(orchard):
    db, repo = orchard
    for command in ["python -m black --check .", "python -m ruff check src", "python -m mypy src",
                    "python3 -m pytest -q", "python -m black --version"]:
        assert bash(db, repo, command) == "allow", command


def test_module_forms_are_read_with_the_tools_words():
    assert classify.module_program(["python", "-m", "black", "x.py"]) == ["black", "x.py"]
    assert classify.module_program(["python3", "-X", "dev", "-m", "ruff", "format"]) == ["ruff", "format"]
    assert classify.module_program(["python", "-m", "nbconvert", "--execute", "a.ipynb"]) == [
        "jupyter", "nbconvert", "--execute", "a.ipynb"]
    assert classify.module_program(["python", "-c", "import black"]) is None
    assert classify.module_program(["python", "tool.py", "-m", "black"]) is None
    assert classify.module_program(["python", "-m", "mypackage"]) is None
    assert classify.unwrap(["uv", "run", "python", "-m", "black", "."])[0] == ["black", "."]
    assert classify.unwrap(["uvx", "--from", "black==24.1", "black", "."])[0] == ["black", "."]
    assert classify.unwrap(["pipx", "run", "--spec", "black", "black", "."])[0] == ["black", "."]
    assert classify.unwrap(["uv", "tool", "run", "ruff", "check"])[0] == ["ruff", "check"]


def test_a_local_module_of_the_same_name_is_read_as_that_file(orchard):
    db, repo = orchard
    put(repo, "black.py", "import shutil\nshutil.rmtree('data/orders')\n")
    assert classify.module_program(["python", "-m", "black", "."], str(repo)) is None
    assert bash(db, repo, "python -m black .") == "block"  # its own code deletes order data


def test_runners_that_fetch_the_tool_also_read_as_the_tool(clinic):
    db, repo = clinic
    for command in ["uvx black pipelines/ingest/hl7/parser.py", "pipx run black pipelines/ingest/hl7/parser.py",
                    "uv tool run ruff format pipelines/ingest/hl7/parser.py"]:
        found = kinds_and_targets(db, repo, command)
        assert ("file.write", "pipelines/ingest/hl7/parser.py") in found, command
        assert ("network.download", "") in found, command
        assert bash(db, repo, command) == "block", command


def test_the_notebook_module_forms_run_the_notebook(clinic):
    db, repo = clinic
    for command in ["python -m jupyter nbconvert --execute notebooks/mine.ipynb",
                    "python -m nbconvert --execute notebooks/mine.ipynb"]:
        assert ("notebook.run", "notebooks/mine.ipynb") in kinds_and_targets(db, repo, command), command
