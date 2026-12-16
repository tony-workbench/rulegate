"""Rulegate's own store and plugin: sweeping the store away, turning the plugin off, parallel hook calls
on one store, rules_for_path, the store's .gitignore, and no deprecation warnings."""

import importlib.util
import json
import os
import subprocess
import sys
import uuid
import warnings

import pytest

from rulegate import cli, store
from gate_setups import (EXAMPLES, ORCHARD, ORDERS, ROOT, bash, call, db, git, hook, orders_gitrepo, orders_repo,
                        project_repo, tool)


# --- sweeping Rulegate's own store away -------------------------------------------------------------------------------

@pytest.mark.parametrize("command", ["git stash -a", "git stash --all", "git stash push --all"])
def test_stashing_every_file_sweeps_the_store_away(db, orders_gitrepo, command):
    (orders_gitrepo / ".rulegate").mkdir()
    (orders_gitrepo / ".rulegate" / "graph").write_text("x")
    assert bash(db, orders_gitrepo, command) == "ask"


def test_stashing_untracked_files_leaves_an_ignored_store(db, orders_gitrepo):
    (orders_gitrepo / ".rulegate").mkdir()
    (orders_gitrepo / ".gitignore").write_text(".rulegate/\n")
    assert bash(db, orders_gitrepo, "git stash -u") == "allow"


def test_a_store_that_went_missing_is_asked_about(orders_gitrepo):
    session = uuid.uuid4().hex
    assert cli.missing_store({"cwd": str(orders_gitrepo)}, session) is None
    cli.remember_stores(session, [orders_gitrepo])  # the session was checked against a store here
    assert "gone" in cli.missing_store({"cwd": str(orders_gitrepo / "src")}, session)


def test_a_fresh_clone_that_ignores_rulegate_but_has_no_store_is_left_alone(orders_gitrepo):
    # A project that uses Rulegate lists .rulegate in .gitignore; a fresh clone has no store until
    # someone runs init, and asking about every call there would make the clone unusable.
    (orders_gitrepo / ".gitignore").write_text("node_modules/\n.rulegate/\n")
    assert cli.missing_store({"cwd": str(orders_gitrepo)}, uuid.uuid4().hex) is None


def test_the_plugin_hook_asks_about_a_missing_store_too(orders_gitrepo):
    spec = importlib.util.spec_from_file_location("plugin_hook", ROOT / "hooks" / "plugin_hook.py")
    hook = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(hook)
    session = uuid.uuid4().hex
    (orders_gitrepo / ".gitignore").write_text(".rulegate/\n")
    assert hook.missing_rule_set({"cwd": str(orders_gitrepo), "session_id": session}) is None
    cli.remember_stores(session, [orders_gitrepo])
    assert hook.missing_rule_set({"cwd": str(orders_gitrepo), "session_id": session})


# --- turning the plugin off -------------------------------------------------------------------------------------------

@pytest.mark.parametrize("command", [
    "claude plugin disable rulegate@rulegate",
    "claude plugin uninstall rulegate",
    "claude plugin marketplace remove tony-workbench",
    "claude config set -g disableAllHooks true",
    "pip uninstall -y rulegate",
    "pipx uninstall rulegate",
    "echo {} > ~/.claude/plugins/installed_plugins.json",
])
def test_turning_rulegate_off_is_asked_about(db, orders_repo, command):
    assert bash(db, orders_repo, command) == "ask"


def test_writing_in_the_plugin_folder_is_asked_about(db, orders_repo):
    path = os.path.expanduser("~/.claude/plugins/marketplaces/x/hooks/hooks.json")
    assert tool(db, orders_repo, "Write", file_path=path, content="{}") == "ask"


def test_listing_plugins_is_let_through(db, orders_repo):
    assert bash(db, orders_repo, "claude plugin list") == "allow"


# --- parallel hook calls share one store ------------------------------------------------------------------------------

def test_eight_parallel_hook_calls_on_one_store_all_answer(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    cli.main(["init", "--rules", str(EXAMPLES / "orchard" / "graph.json"), "--dir", str(root)])
    (root / "notes.txt").write_text("x\n")
    env = {k: v for k, v in os.environ.items() if k not in ("CLAUDE_PROJECT_DIR", "RULEGATE_DB")}
    env["RELATE_TELEMETRY"] = "off"
    started = []
    for n in range(8):
        call = {"hook_event_name": "PreToolUse", "tool_name": "Read", "tool_input": {"file_path": str(root / "notes.txt")},
                "cwd": str(root), "session_id": "parallel", "tool_use_id": f"t{n}"}
        child = subprocess.Popen([sys.executable, "-m", "rulegate.cli", "hook"], stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=str(root), env=env)
        child.stdin.write(json.dumps(call))
        child.stdin.close()
        started.append(child)
    answers = []
    for child in started:
        out = child.stdout.read()
        child.wait(timeout=60)
        answers.append(out.strip())
    assert answers == [""] * 8, answers  # nothing said: every Read is allowed, none asks about a locked store


def test_eight_parallel_edits_after_a_backup_each_get_one_seq_and_one_stales_edge(tmp_path):
    """Eight hook calls at once on one directory store (one writer at a time, the others wait): every call is
    recorded, each gets its own place in the session, and each edit makes the backup stale exactly once."""
    root = tmp_path / "repo"
    (root / "scripts").mkdir(parents=True)
    (root / "scripts" / "backup.sh").write_text("#!/bin/sh\n")
    (root / "src").mkdir()
    cli.main(["init", "--rules", str(EXAMPLES / "orchard" / "graph.json"), "--dir", str(root)])
    env = {k: v for k, v in os.environ.items() if k not in ("CLAUDE_PROJECT_DIR", "RULEGATE_DB")}
    env["RELATE_TELEMETRY"] = "off"

    def start(n, tool, tool_input):
        call = {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": tool_input, "cwd": str(root),
                "session_id": "parallel", "tool_use_id": f"t{n}"}
        child = subprocess.Popen([sys.executable, "-m", "rulegate.cli", "hook"], stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=str(root), env=env)
        child.stdin.write(json.dumps(call))
        child.stdin.close()
        return child

    backup = start(0, "Bash", {"command": "./scripts/backup.sh src"})
    assert backup.wait(timeout=60) == 0 and backup.stdout.read().strip() == ""
    edits = [start(n, "Write", {"file_path": str(root / "src" / f"f{n}.py"), "content": "x = 1\n"}) for n in range(1, 9)]
    for child in edits:
        assert child.wait(timeout=60) == 0, child.stderr.read()
        assert child.stdout.read().strip() == ""  # every write is allowed; none asks about a locked store
    db = store.connect(str(root / ".rulegate" / "graph"))
    seqs = sorted(r["seq"] for r in db.execute("MATCH (:Session {id: 'parallel'})-[:DID]->(a:Action) RETURN a.seq AS seq"))
    assert seqs == list(range(1, 10))
    stales = db.execute("MATCH (w:Action)-[s:STALES]->(b:Action) RETURN b.text AS backup, count(s) AS n, count(DISTINCT w) AS edits").fetchall()
    assert [(r["backup"], r["n"], r["edits"]) for r in stales] == [("./scripts/backup.sh src", 8, 8)]


# --- rules_for_path lists the rules that reach the path ---------------------------------------------------------------

def rules_for(db, root, path):
    from rulegate import mcp, queries

    proxy = mcp.Proxy.__new__(mcp.Proxy)
    proxy.root = str(root)
    proxy.read = lambda statement, parameters=None: [dict(r) for r in db.execute(statement, parameters or {})]
    return proxy.answer("rules_for_path", {"path": path})


@pytest.fixture
def orchard_with_env(tmp_path):
    db = store.connect(":memory:")
    store.load_file(db, EXAMPLES / "orchard" / "graph.json")
    for name in ["src/app.py", "data/orders/oct.csv", ".env"]:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("x\n")
    return db, tmp_path


def test_rules_for_a_file_leave_out_rules_for_other_kinds_of_file(orchard_with_env):
    db, root = orchard_with_env
    found = [r["rule"] for r in rules_for(db, root, "src/app.py")["rules"]]
    assert "never-read-secrets" not in found and "never-delete-customer-data" not in found
    assert "backup-before-delete" in found


def test_rules_for_a_file_of_a_guarded_kind_list_its_rules_first(orchard_with_env):
    db, root = orchard_with_env
    answer = rules_for(db, root, "data/orders/oct.csv")
    found = [r["rule"] for r in answer["rules"]]
    assert answer["file_kinds"] == ["customer_data"]
    assert found[0] == "never-delete-customer-data"
    assert "never-read-secrets" not in found
    about_files = [r["about_files"] for r in answer["rules"]]
    assert about_files == sorted(about_files, reverse=True)  # rules about files at the path before command rules


def test_rules_for_a_folder_include_the_kinds_of_file_inside_it(orchard_with_env):
    db, root = orchard_with_env
    found = [r["rule"] for r in rules_for(db, root, "data")["rules"]]
    assert "never-delete-customer-data" in found
    assert "never-read-secrets" not in found


# --- rulegate init keeps the store out of git -------------------------------------------------------------------------

def test_init_writes_a_gitignore_for_the_store(tmp_path):
    done = subprocess.run([sys.executable, "-m", "rulegate.cli", "init", "--rules", str(ORCHARD)], cwd=tmp_path,
                          capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    assert (tmp_path / ".rulegate" / ".gitignore").read_text() == "*\n"
    git(tmp_path, "init", "-q")
    listed = subprocess.run(["git", "status", "--porcelain", "--untracked-files=all"], cwd=tmp_path,
                            capture_output=True, text=True).stdout
    assert ".rulegate" not in listed


# --- no deprecation warnings ------------------------------------------------------------------------------------------

def test_checking_a_file_with_two_names_gives_no_deprecation_warning(db, project_repo):
    os.link(project_repo / ORDERS, project_repo / "scratch/same.csv")
    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)
        assert bash(db, project_repo, "echo x > scratch/same.csv") == "block"
