"""Graphs, small repositories and helpers shared by the topic test files that run calls through the gate.

Each repository fixture is a small project made for one kind of test:

- bare_repo: a few files holding "x", no git; bare_gitrepo is the same, committed.
- orders_repo: the same files, with order rows in data/; orders_gitrepo is the same, committed.
- env_repo: source, generated code, order data and a .env the .gitignore leaves out; env_gitrepo is it committed.
- project_repo: a project with a backup script, Makefile, package.json, migrations and tests; project_gitrepo is
  it committed, and hooked_project has a .rulegate folder too.
- build_repo: a committed project with build scripts, helper scripts and an sqlite database of orders;
  hooked_build has a .rulegate folder too.
- committed_repo: a committed project with order rows and a .env that is neither tracked nor ignored.
- notebook_repo: source, a notebook, requirements.txt and a backup script.
- small_repo: source, generated code, build output, order data, a migration and a backup script.
- orchard and clinic: (graph, committed repository) pairs for the two example projects.
"""

import io
import json
import sqlite3
import subprocess
import uuid
from pathlib import Path

import pytest

from rulegate import classify, cli, store

ROOT = Path(__file__).parent.parent
EXAMPLES = ROOT / "examples"
ORCHARD = EXAMPLES / "orchard" / "graph.json"
ORDERS = "data/orders/oct.csv"
VOCABULARIES = [ROOT / "src/rulegate/vocabulary.json", ROOT / "docs/self/vocabulary.json",
                *sorted(EXAMPLES.glob("*/vocabulary.json")), *sorted(EXAMPLES.glob("*/graph.json"))]
ORCHARD_FILES = {
    "src/app.py": "x = 1\n", "data/orders/oct.csv": "id,total\n1,9\n", "data/orders/nov.csv": "id,total\n3,7\n",
    "README.md": "# o\n", "docs/guide.md": "guide\n", "scratch/notes.txt": "n\n",
    "scripts/backup.sh": "#!/bin/sh\nmkdir -p .backup && cp -r \"${@:-data}\" .backup/\n",
    "scripts/review.sh": "#!/bin/sh\necho reviewed\n", ".gitignore": ".backup/\n.rulegate/\n",
    ".env.example": "PAYMENT_KEY=\n",
}
CLINIC_FILES = {
    "data/raw/intake_2026-11.csv": "mrn,name\n1,Ann\n", "data/deid/extract.csv": "id,age\n1,40\n",
    "config/credentials/warehouse.keytab": "KEYTAB\n", "infra/main.tf": "resource \"x\" \"y\" {}\n",
    "pipelines/run.py": "print(1)\n", ".gitignore": ".rulegate/\n",
}


# --- helpers ---------------------------------------------------------------------------------------------------------

def git(root, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "init.defaultBranch=main",
                    *args], cwd=root, check=True, capture_output=True)


def put(repo, path, text):
    (repo / path).parent.mkdir(parents=True, exist_ok=True)
    (repo / path).write_text(text)


def commit(repo):
    git(repo, "init", "-q")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "start")
    return repo


def graph(name):
    db = store.connect(":memory:")
    store.load_file(db, EXAMPLES / name / "graph.json")
    return db


def make(tmp_path, files, env=True):
    for name, text in files.items():
        put(tmp_path, name, text)
        if name.endswith(".sh"):
            (tmp_path / name).chmod(0o755)
    commit(tmp_path)
    if env:
        put(tmp_path, ".env", "PAYMENT_KEY=1\n")  # neither tracked nor ignored
    return tmp_path


def call(repo, session, tool="Bash", **tool_input):
    return {"tool_name": tool, "tool_input": tool_input, "cwd": str(repo), "session_id": session,
            "tool_use_id": uuid.uuid4().hex}


def bash(db, repo, command, session=None):
    session = session or uuid.uuid4().hex
    return cli.simulate(db, call(repo, session, command=command), repo, session)[0]


def tool(db, repo, name, session=None, **tool_input):
    session = session or uuid.uuid4().hex
    return cli.simulate(db, call(repo, session, name, **tool_input), repo, session)[0]


def run_explained(db, repo, command, session=None):
    """(worst decision, explanations) for a Bash call; it counts as run when allowed."""
    session = session or uuid.uuid4().hex
    worst, verdicts = cli.simulate(db, call(repo, session, command=command), repo, session)
    return worst, "\n".join(v.explain() for v in verdicts)


def run_tool(db, repo, tool, tool_input):
    """A file tool call, with its paths made absolute, in one session for the whole module."""
    for key in ("file_path", "notebook_path", "path"):
        if key in tool_input:
            tool_input[key] = str(repo / tool_input[key])
    call = {"tool_name": tool, "tool_input": tool_input, "cwd": str(repo)}
    return cli.simulate(db, call, repo, "file-tools")


def write(db, repo, session, path, content):
    """The session writes a file (a Write the hook allowed), and the file is there."""
    decision = tool(db, repo, "Write", session, file_path=str(repo / path), content=content)
    put(repo, path, content)
    return decision


def write_if_allowed(db, repo, session, path, content):
    """The Write tool, run as the hook would let it run: the file is written only when allowed."""
    decision = tool(db, repo, "Write", session, file_path=str(repo / path), content=content)
    if decision == "allow":
        put(repo, path, content)
    return decision


def edit(db, repo, session, path, old, new):
    decision = tool(db, repo, "Edit", session, file_path=str(repo / path), old_string=old, new_string=new)
    (repo / path).write_text((repo / path).read_text().replace(old, new, 1))
    return decision


def run_script(db, repo, session, script, code):
    """The session writes a script and runs it for real (as the hook would let it), so its files are there."""
    assert write(db, repo, session, script, code) == "allow"
    decision = bash(db, repo, f"python3 {script}", session)
    if decision == "allow":
        subprocess.run(["python3", script], cwd=repo, check=True, capture_output=True)
    return decision


def kinds_and_targets(db, repo, command):
    found = classify.Classifier(db, str(repo)).tool({"tool_name": "Bash", "tool_input": {"command": command},
                                                     "cwd": str(repo)})
    return [(a.kind, a.target) for a in found]


def kinds_of(db, repo, command):
    found = classify.Classifier(db, repo).tool({"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(repo)})
    return [a.kind for a in found if a.kind]


def decide(db, repo, command, session):
    return cli.simulate(db, {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(repo)}, repo, session)[0]


def deletes(db, repo, command):
    found = classify.Classifier(db, repo).tool({"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(repo)})
    return sorted({(a.kind, a.target) for a in found if a.kind.startswith("delete")}), [a for a in found if a.unknown]


# --- graphs ----------------------------------------------------------------------------------------------------------

@pytest.fixture
def db():
    """The orchard graph, fresh for each test."""
    return graph("orchard")


@pytest.fixture(scope="module", params=["orchard", "clinic"])
def example_db(request):
    """Each example graph in turn, shared by the tests of one module."""
    return graph(request.param)


@pytest.fixture(scope="module")
def shared_db():
    """The orchard graph, shared by the tests of one module."""
    return graph("orchard")


@pytest.fixture
def orchard(tmp_path):
    return graph("orchard"), make(tmp_path, ORCHARD_FILES)


@pytest.fixture
def clinic(tmp_path):
    return graph("clinic"), make(tmp_path, CLINIC_FILES)


# --- repositories ----------------------------------------------------------------------------------------------------

BARE_FILES = ["src/app.py", "src/util/old.py", "data/orders/oct.csv", "data/customers/c.csv", "scripts/backup.sh",
              "scratch/tmp.txt", "tests/__init__.py", "README.md"]


@pytest.fixture
def bare_repo(tmp_path):
    for name in BARE_FILES:
        put(tmp_path, name, "x\n")
    return tmp_path


@pytest.fixture
def bare_gitrepo(bare_repo):
    return commit(bare_repo)


@pytest.fixture
def orders_repo(tmp_path):
    for name in BARE_FILES:
        put(tmp_path, name, "id,total\n1,9\n" if name.startswith("data/") else "x\n")
    return tmp_path


@pytest.fixture
def orders_gitrepo(orders_repo):
    return commit(orders_repo)


@pytest.fixture
def env_repo(tmp_path):
    for name in ["src/app.py", "src/api/__init__.py", "src/api/generated/client.py", "data/orders/oct.csv",
                 "data/customers/c.csv", "scripts/backup.sh", "scripts/review.sh", "scratch/tmp.txt", "README.md",
                 ".env", ".gitignore"]:
        put(tmp_path, name, "id,total\n1,9\n" if name.startswith("data/") else
            "KEY=x\n" if name == ".env" else ".env\n" if name == ".gitignore" else "x = 1\n")
    return tmp_path


@pytest.fixture
def env_gitrepo(env_repo):
    return commit(env_repo)


@pytest.fixture
def project_repo(tmp_path):
    for name in ["src/app.py", "src/util.py", "src/api/__init__.py", "src/api/schema.json",
                 "src/api/generated/client.py", "data/orders/oct.csv", "data/customers/c.csv", "scripts/backup.sh",
                 "scratch/tmp.txt", "README.md", "Makefile", "package.json", "pyproject.toml", "tests/test_app.py",
                 "tests/test_util.py", "db/migrations/001_init.sql"]:
        put(tmp_path, name, "id,total\n1,9\n" if name.startswith("data/") else
            '{"version": "0.1"}\n' if name.endswith(".json") else "x = 1\n")
    (tmp_path / "scripts/backup.sh").write_text('#!/bin/sh\nmkdir -p .backup && cp -R "$@" .backup/\n')
    (tmp_path / "scripts/backup.sh").chmod(0o755)
    (tmp_path / ".gitignore").write_text(".backup/\n.rulegate/\n")
    return tmp_path


@pytest.fixture
def project_gitrepo(project_repo):
    return commit(project_repo)


@pytest.fixture
def hooked_project(project_gitrepo):
    (project_gitrepo / ".rulegate").mkdir()
    return project_gitrepo


@pytest.fixture
def build_repo(tmp_path):
    for name in ["src/app.py", "src/api/__init__.py", "src/api/generated/client.py", "data/orders/oct.csv",
                 "README.md", "tests/test_app.py", "tests/conftest.py", "db/migrations/001_init.sql",
                 "scratch/notes.txt"]:
        put(tmp_path, name, "id,total\n1,9\n" if name.startswith("data/") else "x = 1\n")
    put(tmp_path, "package.json", '{"name": "orch", "version": "1.0.0", "scripts": {"build": "mkdir -p dist && '
                                  'echo ok > dist/app.js"}}\n')
    put(tmp_path, "Makefile", "build:\n\tmkdir -p dist && echo ok > dist/out.txt\n")
    for name in ("backup", "review", "deploy"):
        put(tmp_path, f"scripts/{name}.sh", "#!/bin/sh\necho ok\n")
        (tmp_path / f"scripts/{name}.sh").chmod(0o755)
    put(tmp_path, "tools/mkout.sh", "#!/bin/sh\nmkdir -p out/reports && echo r > out/reports/r.txt\n")
    put(tmp_path, "tools/venv.sh", "#!/bin/sh\nmkdir -p .venv/bin && printf '*\\n' > .venv/.gitignore && "
                                   "touch .venv/bin/python\n")
    put(tmp_path, "db/reset.sql", "DROP TABLE orders;\n")
    con = sqlite3.connect(tmp_path / "data/shop.sqlite")
    con.execute("CREATE TABLE orders (id INT, total INT)")
    con.commit()
    con.close()
    put(tmp_path, ".gitignore", ".backup/\n.rulegate/\ndist/\n")
    return commit(tmp_path)


@pytest.fixture
def hooked_build(build_repo):
    (build_repo / ".rulegate").mkdir()
    return build_repo


@pytest.fixture
def committed_repo(tmp_path):
    for name in ["src/app.py", "src/api/__init__.py", "src/api/generated/client.py", "data/orders/oct.csv",
                 "data/orders/nov.csv", "README.md", "tests/test_app.py", "db/migrations/001_init.sql",
                 "scratch/notes.txt", "scripts/report.py"]:
        put(tmp_path, name, "id,total\n1,9\n\n2,5\n" if name.startswith("data/") else "x = 1\n")
    put(tmp_path, "scripts/backup.sh", "#!/bin/sh\necho ok\n")
    (tmp_path / "scripts/backup.sh").chmod(0o755)
    put(tmp_path, ".gitignore", ".backup/\n.rulegate/\ndist/\n")
    commit(tmp_path)
    put(tmp_path, ".env", "PAYMENT_KEY=1\n")  # neither tracked nor ignored
    return tmp_path


@pytest.fixture
def notebook_repo(tmp_path):
    for name in ["src/app.py", "analysis.ipynb", "requirements.txt", "scripts/backup.sh"]:
        put(tmp_path, name, "x\n")
    return tmp_path


@pytest.fixture
def small_repo(tmp_path):
    for name in ["src/app.py", "src/util/old.py", "src/api/generated/client.py", "build/x.js", "data/orders/oct.csv",
                 "db/migrations/001_init.sql", "scripts/backup.sh", "scratch/tmp.txt"]:
        put(tmp_path, name, "x\n")
    return tmp_path


# --- the real hook ---------------------------------------------------------------------------------------------------

@pytest.fixture
def hook(db, monkeypatch, capsys):
    """Run calls through the real hook: PreToolUse, then (if allowed) the command, then PostToolUse."""
    monkeypatch.setattr(cli.store, "connect", lambda path: db)

    def go(repo, session, command):
        use_id = uuid.uuid4().hex
        base = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(repo), "session_id": session,
                "tool_use_id": use_id}
        monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({**base, "hook_event_name": "PreToolUse"})))
        cli.cmd_hook(None)
        out = capsys.readouterr().out
        decision = json.loads(out)["hookSpecificOutput"]["permissionDecision"] if out else "allow"
        if decision != "allow":
            return decision
        done = subprocess.run(["bash", "-c", command], cwd=repo, capture_output=True, text=True)
        response = {"stdout": done.stdout, "stderr": done.stderr, "interrupted": False, "exit_code": done.returncode}
        monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({**base, "hook_event_name": "PostToolUse",
                                                                 "tool_response": response})))
        cli.cmd_hook(None)
        capsys.readouterr()
        return decision

    return go
