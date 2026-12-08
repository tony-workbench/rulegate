"""A prerequisite counts only once it really ran and worked.

The hook records an allowed call as pending; PostToolUse marks it done only when the tool says it
succeeded, and PostToolUseFailure never does. Inside one command, an earlier backup counts for a later
delete only when the delete runs just if the backup worked (`backup && rm`); `;`, `||`, `|` and `&`
do not wait for it. A backup whose script is not there cannot run, so it never counts.
"""

import io
import json
from pathlib import Path

import pytest

from rulegate import cli, store

ROOT = Path(__file__).parent.parent
ORCHARD = ROOT / "examples" / "orchard" / "graph.json"
BACKUP = "./scripts/backup.sh src/list.txt"


@pytest.fixture
def db():
    db = store.connect(":memory:")
    store.load_file(db, ORCHARD)
    return db


@pytest.fixture
def repo(tmp_path):
    for name in ["src/list.txt", "scripts/backup.sh", "scratch/log.txt"]:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("x\n")
    return tmp_path


def decisions(db, repo, command, session="s"):
    _, verdicts = cli.decide(db, {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(repo)}, repo, session)
    return [v.decision for v in verdicts]


@pytest.mark.parametrize("command, expect", [
    (f"{BACKUP} && rm src/list.txt", ["allow", "allow"]),
    (f"{BACKUP} || true; rm src/list.txt", ["allow", "do_first"]),
    (f"{BACKUP}; rm src/list.txt", ["allow", "do_first"]),
    (f"{BACKUP} || true && rm src/list.txt", ["allow", "do_first"]),
    (f"{BACKUP} | tee scratch/log.txt && rm src/list.txt", ["allow", "do_first"]),
    (f"{BACKUP} & rm src/list.txt", ["allow", "do_first"]),
    (f"! {BACKUP} && rm src/list.txt", ["allow", "do_first"]),
    (f"false || {BACKUP} && rm src/list.txt", ["allow", "do_first"]),
    (f"{BACKUP} && ls && rm src/list.txt", ["allow", "allow"]),
    (f"bash -c '{BACKUP} || true; rm src/list.txt'", ["allow", "do_first"]),
    (f"bash -c '{BACKUP} && rm src/list.txt'", ["allow", "allow"]),
    (f"bash -c '{BACKUP} || true' && rm src/list.txt", ["allow", "do_first"]),
    (f"bash -c '{BACKUP}' && rm src/list.txt", ["allow", "allow"]),
])
def test_a_backup_in_the_same_command_counts_only_when_the_delete_waits_for_it(db, repo, command, expect):
    assert decisions(db, repo, command) == expect


def test_a_backup_whose_script_is_missing_never_counts(db, repo):
    (repo / "scripts" / "backup.sh").unlink()
    assert decisions(db, repo, f"{BACKUP} && rm src/list.txt") == ["allow", "do_first"]
    assert cli.simulate(db, {"tool_name": "Bash", "tool_input": {"command": BACKUP}, "cwd": str(repo)}, repo, "m")[0] == "allow"
    assert decisions(db, repo, "rm src/list.txt", "m") == ["do_first"]


def test_a_backup_that_failed_does_not_count(db, repo):
    call = {"tool_name": "Bash", "tool_input": {"command": BACKUP}, "cwd": str(repo)}
    assert cli.simulate(db, call, repo, "f", ok=False)[0] == "allow"
    assert decisions(db, repo, "rm src/list.txt", "f") == ["do_first"]
    assert cli.simulate(db, call, repo, "f", ok=True)[0] == "allow"
    assert decisions(db, repo, "rm src/list.txt", "f") == ["allow"]


@pytest.fixture
def hook(db, repo, monkeypatch, capsys):
    (repo / ".rulegate").mkdir()
    monkeypatch.setattr(cli.store, "connect", lambda path: db)

    def run(event, command, use_id, **extra):
        call = {"hook_event_name": event, "tool_name": "Bash", "tool_input": {"command": command},
                "cwd": str(repo), "session_id": "h", "tool_use_id": use_id, **extra}
        monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(call)))
        cli.cmd_hook(None)
        out = capsys.readouterr().out
        return json.loads(out)["hookSpecificOutput"]["permissionDecision"] if out else "allow"

    return run


def test_the_hook_counts_a_backup_only_after_it_ran_and_worked(hook):
    ok = {"tool_response": {"stdout": "", "stderr": "", "interrupted": False, "isImage": False}}
    assert hook("PreToolUse", BACKUP, "b1") == "allow"
    assert hook("PreToolUse", "rm src/list.txt", "r1") == "deny"           # the backup has not run yet
    assert hook("PostToolUseFailure", BACKUP, "b1", error="Exit code 1\nno space left") == "allow"
    assert hook("PreToolUse", "rm src/list.txt", "r2") == "deny"           # it ran and failed
    assert hook("PreToolUse", BACKUP, "b2") == "allow"
    assert hook("PostToolUse", BACKUP, "b2", tool_response={**ok["tool_response"], "interrupted": True}) == "allow"
    assert hook("PreToolUse", "rm src/list.txt", "r3") == "deny"           # it was stopped halfway
    assert hook("PreToolUse", BACKUP, "b3") == "allow"
    assert hook("PostToolUse", BACKUP, "b3", **ok) == "allow"
    assert hook("PreToolUse", "rm src/list.txt", "r4") == "allow"          # it ran and worked


def test_the_hook_does_not_count_a_backup_whose_failure_the_command_hides(hook):
    ok = {"tool_response": {"stdout": "", "stderr": "", "interrupted": False, "isImage": False}}
    assert hook("PreToolUse", f"{BACKUP} || true", "b1") == "allow"
    assert hook("PostToolUse", f"{BACKUP} || true", "b1", **ok) == "allow"  # exit 0 says nothing about the backup
    assert hook("PreToolUse", "rm src/list.txt", "r1") == "deny"
    assert hook("PreToolUse", f"{BACKUP}; echo done", "b2") == "allow"
    assert hook("PostToolUse", f"{BACKUP}; echo done", "b2", **ok) == "allow"
    assert hook("PreToolUse", "rm src/list.txt", "r2") == "deny"


def test_the_hook_does_not_count_a_backup_still_running_in_the_background(hook):
    response = {"tool_response": {"stdout": "", "stderr": "", "interrupted": False, "backgroundTaskId": "x1"}}
    assert hook("PreToolUse", BACKUP, "b1") == "allow"
    assert hook("PostToolUse", BACKUP, "b1", **response) == "allow"
    assert hook("PreToolUse", "rm src/list.txt", "r1") == "deny"


def test_rulegate_check_reads_one_command_the_same_way(db, repo, monkeypatch, capsys):
    (repo / ".rulegate").mkdir()
    monkeypatch.setattr(cli.store, "connect", lambda path: db)
    monkeypatch.chdir(repo)
    for command, code in [(f"{BACKUP} && rm src/list.txt", 0), (f"{BACKUP} || true; rm src/list.txt", 2)]:
        with pytest.raises(SystemExit) as done:
            cli.main(["check", command])
        assert done.value.code == code, capsys.readouterr().out


def test_emptying_a_file_is_one_change_so_its_delete_does_not_make_the_backup_stale_for_its_write(repo):
    # A backup kind that is not marked as a copy, and a rule that wants a backup before a write too.
    data = json.loads(ORCHARD.read_text())
    for kind in data["kinds"]:
        if kind["id"] == "backup":
            kind.pop("copies", None)
    data["rules"].append({**next(r for r in data["rules"] if r["id"] == "backup-before-delete"),
                          "id": "backup-before-write", "governs": ["file.write"], "text": "Back up before overwriting."})
    db = store.connect(":memory:")
    store.load(db, data)
    call = {"tool_name": "Bash", "tool_input": {"command": BACKUP}, "cwd": str(repo)}
    assert cli.simulate(db, call, repo, "e")[0] == "allow"
    assert decisions(db, repo, ": > src/list.txt", "e") == ["allow", "allow"]
    # Two commands are two changes: the backup is stale for the second.
    assert cli.simulate(db, call, repo, "e2")[0] == "allow"
    assert decisions(db, repo, "rm src/list.txt && touch src/list.txt", "e2") == ["allow", "do_first"]
