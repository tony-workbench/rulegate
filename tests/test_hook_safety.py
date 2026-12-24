"""The hook cannot be stepped around: from a subfolder, from outside the repo, or by making Rulegate fail.

Also: what Rulegate records and prints hides keys and passwords, and a rule that would decide
nothing is refused.
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from rulegate import cli, gate, install, store

ROOT = Path(__file__).parent.parent
EXAMPLE = ROOT / "examples" / "orchard" / "graph.json"
PLUGIN_HOOK = ROOT / "hooks" / "plugin_hook.py"
WIPE = "MATCH (r:Rule) DETACH DELETE r"


def clean_env(**extra):
    env = {k: v for k, v in os.environ.items() if k not in ("CLAUDE_PROJECT_DIR", "RULEGATE_DB")}
    return {**env, **extra}


def hook(cwd, command, env=None, code=None):
    """Run `rulegate hook` as Claude Code does; returns the decision, or None when it says nothing."""
    call = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": command},
            "cwd": str(cwd), "session_id": "safety", "tool_use_id": "t1"}
    program = ["-c", code] if code else ["-m", "rulegate.cli", "hook"]
    done = subprocess.run([sys.executable, *program], input=json.dumps(call), capture_output=True, text=True,
                          env=env or clean_env(), cwd=str(cwd), timeout=120)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)["hookSpecificOutput"]["permissionDecision"] if done.stdout.strip() else None


@pytest.fixture(scope="module")
def repo(tmp_path_factory):
    root = tmp_path_factory.mktemp("repo")
    cli.main(["init", "--rules", str(EXAMPLE), "--dir", str(root)])
    (root / "src").mkdir()
    (root / "db" / "migrations").mkdir(parents=True)
    (root / "db" / "migrations" / "001.sql").write_text("create table t (id int);\n")
    return root


# 1. Rulegate's own store is protected from any folder and by any path.

def test_the_store_is_protected_from_the_repo_root(repo):
    assert hook(repo, f"relate -d .rulegate/graph '{WIPE}'") == "ask"


def test_the_store_is_protected_from_a_subfolder(repo):
    assert hook(repo / "src", f"relate -d ../.rulegate/graph '{WIPE}'") == "ask"


def test_the_store_is_protected_by_its_absolute_path(repo):
    assert hook(repo / "src", f"relate -d {repo}/.rulegate/graph '{WIPE}'") == "ask"
    assert hook(repo, f"relate -d {repo}/.rulegate/graph '{WIPE}'") == "ask"


def test_a_subfolder_reading_its_own_files_is_not_mistaken_for_the_store(repo):
    assert cli.self_change({"tool_name": "Bash", "tool_input": {"command": "ls ../src"}, "cwd": str(repo / "src")},
                           [], repo) is None


# 2. A session started outside the repo is still checked.

def test_a_delete_from_outside_the_repo_is_decided_by_the_repos_rules(repo, tmp_path):
    assert hook(tmp_path, f"rm -r {repo}/db/migrations") == "deny"


def test_a_push_from_outside_the_repo_is_decided_by_the_repos_rules(repo, tmp_path):
    assert hook(tmp_path, f"git -C {repo} push --force origin main") == "deny"


def test_the_project_folder_claude_code_names_is_used(repo, tmp_path):
    assert hook(tmp_path, "git push --force origin main") is None
    assert hook(tmp_path, "git push --force origin main", env=clean_env(CLAUDE_PROJECT_DIR=str(repo))) == "deny"


@pytest.fixture(scope="module")
def lenient(tmp_path_factory):
    """A second repository whose only rule is about deploys: nothing in it stops a delete."""
    root = tmp_path_factory.mktemp("lenient")
    data = json.loads(EXAMPLE.read_text())
    rules = {"kinds": data["kinds"], "resources": data["resources"],
             "scopes": [{"id": "global", "path": None}], "sources": [{"id": "notes", "file": "AGENTS.md"}],
             "incidents": [], "rules": [{"id": "ask-before-deploy", "text": "Ask before deploying.", "effect": "ask_first",
                                         "governs": ["deploy"], "scope": "global", "source": "notes"}]}
    (root / "rules.json").write_text(json.dumps(rules))
    cli.main(["init", "--rules", str(root / "rules.json"), "--dir", str(root)])
    return root


def test_a_delete_in_another_repo_is_decided_by_that_repos_rules(repo, lenient):
    assert hook(lenient, "rm -r scratch-folder") is None  # the lenient repo itself allows deletes
    assert hook(lenient, f"rm -r {repo}/db/migrations") == "deny"
    assert hook(lenient, f"rm -r {repo}/db/migrations", code=None,
                env=clean_env(CLAUDE_PROJECT_DIR=str(lenient))) == "deny"


def test_every_rule_set_a_call_reaches_is_consulted(repo, lenient):
    call = {"cwd": str(lenient / "sub"), "tool_input": {"command": f"rm -r {repo}/db/migrations && ls"}}
    assert cli.hook_roots(call) == [lenient.resolve(), repo.resolve()]
    assert cli.hook_roots({"cwd": str(lenient), "tool_input": {"command": "rm -r build && ls src"}}) == [lenient.resolve()]


def test_the_plugin_hook_consults_the_other_repo_too(repo, lenient, tmp_path):
    empty = tmp_path / "nobin"
    empty.mkdir()
    (lenient / ".claude").mkdir(exist_ok=True)
    (lenient / ".claude" / "settings.json").write_text(
        '{"hooks": {"PreToolUse": [{"hooks": [{"type": "command", "command": "rulegate hook"}]}]}}')
    try:
        # The lenient repo's settings name `rulegate hook`, but no rulegate is on PATH, so that hook
        # cannot run: the plugin still asks about a delete in the other repo.
        out = plugin(lenient, bash_call(lenient, f"rm -r {repo}/db/migrations"), str(empty))
        assert out["permissionDecision"] == "ask"
    finally:
        (lenient / ".claude" / "settings.json").unlink()


def test_a_folder_with_no_rule_set_is_left_alone(tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    assert hook(tmp_path, f"rm -r {other}") is None


# 3. A failure inside Rulegate asks; it never lets the call through.

FAIL_IMPORT = "import sys; sys.modules['rulegate.gate'] = None; sys.argv = ['rulegate', 'hook']; from rulegate.cli import main; main()"
RAISE_ON_IMPORT = """
import sys
class Stop:
    def find_spec(self, name, path=None, target=None):
        if name == 'rulegate.classify':
            raise KeyboardInterrupt
sys.meta_path.insert(0, Stop())
sys.argv = ['rulegate', 'hook']
from rulegate.cli import main
main()
"""


@pytest.mark.parametrize("code", [FAIL_IMPORT, RAISE_ON_IMPORT], ids=["import-error", "base-exception"])
def test_the_hook_asks_when_rulegate_cannot_be_imported(repo, code):
    assert hook(repo, "rm -r db/migrations", code=code) == "ask"


def test_the_hook_asks_when_its_arguments_are_wrong(repo):
    done = subprocess.run([sys.executable, "-m", "rulegate.cli", "hook", "--no-such-option"], input="{}",
                          capture_output=True, text=True, env=clean_env(), cwd=repo, timeout=60)
    assert done.returncode == 0
    assert json.loads(done.stdout)["hookSpecificOutput"]["permissionDecision"] == "ask"


def test_the_hook_asks_when_deciding_raises_a_base_exception(repo, monkeypatch, capsys):
    def stop(*args, **kwargs):
        raise SystemExit(3)
    monkeypatch.setattr(cli, "decide", stop)
    monkeypatch.setattr("sys.stdin", __import__("io").StringIO(json.dumps(
        {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "ls"}, "cwd": str(repo)})))
    cli.cmd_hook(None)
    out = json.loads(capsys.readouterr().out)["hookSpecificOutput"]
    assert out["permissionDecision"] == "ask" and "SystemExit" in out["permissionDecisionReason"]


def plugin(cwd, stdin, path, code=None, env=None):
    """Run the plugin hook; by default with an empty home folder, so this machine's own settings play no part."""
    import tempfile

    program = ["-c", code] if code else [str(PLUGIN_HOOK)]
    env = env or clean_env(HOME=tempfile.mkdtemp(prefix="rulegate-home-"))
    done = subprocess.run([sys.executable, *program], input=stdin, capture_output=True, text=True,
                          env={**env, "PATH": path}, cwd=str(cwd), timeout=120)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)["hookSpecificOutput"] if done.stdout.strip() else None


def bash_call(cwd, command):
    return json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": command},
                       "cwd": str(cwd), "session_id": "plugin"})


def test_the_plugin_hook_asks_when_a_module_it_needs_cannot_be_imported(repo):
    code = f"import sys, runpy; sys.modules['shutil'] = None; runpy.run_path({str(PLUGIN_HOOK)!r}, run_name='__main__')"
    out = plugin(repo, bash_call(repo, "rm -r db/migrations"), os.environ["PATH"], code=code)
    assert out["permissionDecision"] == "ask" and out["permissionDecisionReason"]


def test_the_plugin_hook_asks_when_the_call_cannot_be_read(repo):
    assert plugin(repo, "not json", os.environ["PATH"])["permissionDecision"] == "ask"


def test_the_plugin_hook_asks_when_rulegate_fails(repo, tmp_path):
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "rulegate").write_text("#!/bin/sh\necho 'Traceback: boom' >&2\nexit 1\n")
    (fake / "rulegate").chmod(0o755)
    out = plugin(repo, bash_call(repo, "rm -r db/migrations"), f"{fake}:/usr/bin:/bin")
    assert out["permissionDecision"] == "ask" and "exit" in out["permissionDecisionReason"].lower()


def test_the_plugin_hook_finds_the_repo_from_outside_it(repo, tmp_path):
    empty = tmp_path / "nobin"
    empty.mkdir()
    # No rulegate on PATH: it asks rather than staying silent, because the target is in a repo with rules.
    out = plugin(tmp_path, bash_call(tmp_path, f"rm -r {repo}/db/migrations"), str(empty))
    assert out["permissionDecision"] == "ask"
    out = plugin(tmp_path, bash_call(tmp_path, "ls"), str(empty), env=clean_env(CLAUDE_PROJECT_DIR=str(repo)))
    assert out["permissionDecision"] == "ask"
    assert plugin(tmp_path, bash_call(tmp_path, f"ls {tmp_path}"), str(empty)) is None


@pytest.mark.skipif(not shutil.which("rulegate"), reason="needs rulegate on PATH, as after pip install")
def test_the_plugin_hook_decides_a_delete_from_outside_the_repo(repo, tmp_path):
    out = plugin(tmp_path, bash_call(tmp_path, f"rm -r {repo}/db/migrations"), os.environ["PATH"])
    assert out["permissionDecision"] == "deny"


# 5. Passwords and tokens never reach the history.

@pytest.mark.parametrize("command, secret", [
    ("curl -u alice:FAKEPASS111 https://example.test", "FAKEPASS111"),
    ("curl --user alice:FAKEPASS222 https://example.test", "FAKEPASS222"),
    ("curl -ualice:FAKEPASS333 https://example.test", "FAKEPASS333"),
    ("mysql -u root -pFAKEPASS444 shop", "FAKEPASS444"),
    ("mysqldump -uroot -pFAKEPASS555 shop > dump.sql", "FAKEPASS555"),
    ("mysql --password=FAKEPASS666 shop", "FAKEPASS666"),
    ("curl -H 'Authorization: token FAKETOK777' https://example.test", "FAKETOK777"),
    ("curl -H \"Authorization: Bearer FAKE8\" https://example.test", "FAKE8"),
    ("curl -H 'authorization:Basic FAKE9' https://example.test", "FAKE9"),
])
def test_redact_hides_passwords_and_tokens(command, secret):
    hidden = gate.redact(command)
    assert secret not in hidden and "[hidden]" in hidden


@pytest.mark.parametrize("command", ["mkdir -p build/out", "ssh -p 2222 host", "curl -H 'Accept: text/plain' x"])
def test_redact_leaves_ordinary_commands_alone(command):
    assert gate.redact(command) == command


def test_the_target_is_redacted_before_it_is_recorded():
    seen = {}

    class DB:
        def execute(self, statement, params=None):
            seen.update(params or {})
            return self

        def single(self):
            return None

    action = __import__("rulegate.classify", fromlist=["Action"]).Action(
        "net.fetch", "https://alice:FAKEPASS000@example.test/x", True, text="curl https://alice:FAKEPASS000@example.test/x")
    gate.record(DB(), action, gate.Verdict("allow", action))
    assert "FAKEPASS000" not in seen["target"] and "FAKEPASS000" not in seen["text"]


# 6. A "do this first" rule with nothing to do first is refused.

def test_a_require_first_rule_with_no_requirement_is_refused():
    data = json.loads(EXAMPLE.read_text())
    rule = next(r for r in data["rules"] if r["effect"] == "require_first")
    rule["requires"] = []
    db = store.connect(":memory:")
    with pytest.raises(store.RuleSetError, match="requires"):
        store.load(db, data)


# 9 and 10. Reading says which model it uses before the long call, and says so when the model is fake.

def test_read_says_which_model_it_calls_and_that_it_is_fake(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("RULEGATE_FAKE_MODEL", "1")
    files = ROOT / "examples" / "orchard" / "files"
    cli.main(["read", "--root", str(files), "--home", str(files / "home"), "--name", "orchard",
              "--out", str(tmp_path / "rules.json")])
    err = capsys.readouterr().err.splitlines()
    assert sum("fake model" in line.lower() for line in err) == 1
    reading = [line for line in err if line.startswith("Reading ")]
    assert len(reading) == 1 and "gemini/fake-dry-run" in reading[0] and "a minute or two" in reading[0]


def test_a_replayed_read_calls_no_model_and_says_nothing_about_one(tmp_path, capsys):
    files = ROOT / "examples" / "orchard" / "files"
    with pytest.raises(SystemExit):
        cli.main(["read", "--root", str(files), "--home", str(files / "home"), "--replay", str(tmp_path / "none.json")])
    assert "Reading " not in capsys.readouterr().err


# 11. The plugin stays quiet only when the session's own project already runs `rulegate hook`.

VENV_RULEGATE = Path(sys.executable).parent / "rulegate"


def fake_bin(tmp_path, body="exit 0"):
    """A folder with a stand-in `rulegate` command."""
    folder = tmp_path / "fakebin"
    folder.mkdir(exist_ok=True)
    (folder / "rulegate").write_text(f"#!/bin/sh\n{body}\n")
    (folder / "rulegate").chmod(0o755)
    return folder


def settings_with(command="rulegate hook", event="PreToolUse", matcher=install.MATCHER):
    return json.dumps({"hooks": {event: [{"matcher": matcher, "hooks": [{"type": "command", "command": command}]}]}})


@pytest.fixture
def guarded(tmp_path):
    """A repo with rules (and `rulegate hook` in its own settings) next to a project with neither."""
    root = tmp_path / "guarded"
    root.mkdir()
    cli.main(["init", "--rules", str(EXAMPLE), "--dir", str(root)])
    (root / "db" / "migrations").mkdir(parents=True)
    (root / "db" / "migrations" / "001.sql").write_text("create table t (id int);\n")
    (root / ".claude").mkdir()
    (root / ".claude" / "settings.json").write_text(settings_with())
    project = tmp_path / "x"
    project.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    return root, project, home


def test_another_repos_hook_settings_do_not_silence_the_plugin(guarded, tmp_path):
    root, project, home = guarded
    env = clean_env(HOME=str(home), CLAUDE_PROJECT_DIR=str(project))
    # The session runs in x, which never loads the guarded repo's settings, so nobody else checks this.
    out = plugin(project, bash_call(project, f"rm -rf {root}/db/migrations"), str(tmp_path / "nobin"), env=env)
    assert out and out["permissionDecision"] == "ask"


def test_the_sessions_own_hook_settings_do_silence_the_plugin(guarded, tmp_path):
    root, project, home = guarded
    bin_ = fake_bin(tmp_path, "echo should-not-run >&2; exit 1")
    env = clean_env(HOME=str(home), CLAUDE_PROJECT_DIR=str(project))
    call = bash_call(project, f"rm -rf {root}/db/migrations")
    (project / ".claude").mkdir()
    for where in (project / ".claude" / "settings.json", project / ".claude" / "settings.local.json",
                  home / ".claude" / "settings.json"):
        where.parent.mkdir(exist_ok=True)
        where.write_text(settings_with())
        assert plugin(project, call, f"{bin_}:/usr/bin:/bin", env=env) is None, where
        where.unlink()


@pytest.mark.parametrize("settings", [
    json.dumps({"permissions": {"allow": ["Bash(rulegate hook)"]}}),          # only mentions the words
    settings_with(event="PostToolUse"),                                     # not a PreToolUse hook
    settings_with(matcher="Write"),                                         # does not run for Bash
    settings_with(command="echo rulegate hook"),                            # does not run rulegate
    json.dumps({**json.loads(settings_with()), "disableAllHooks": True}),   # hooks are off
])
def test_settings_that_do_not_run_rulegate_hook_on_this_call_do_not_silence_the_plugin(guarded, tmp_path, settings):
    root, project, home = guarded
    bin_ = fake_bin(tmp_path, "echo '{\"hookSpecificOutput\": {\"hookEventName\": \"PreToolUse\", "
                              "\"permissionDecision\": \"deny\", \"permissionDecisionReason\": \"checked\"}}'")
    (project / ".claude").mkdir()
    (project / ".claude" / "settings.json").write_text(settings)
    env = clean_env(HOME=str(home), CLAUDE_PROJECT_DIR=str(project))
    out = plugin(project, bash_call(project, f"rm -rf {root}/db/migrations"), f"{bin_}:/usr/bin:/bin", env=env)
    assert out and out["permissionDecision"] == "deny"


def test_hook_settings_whose_rulegate_is_missing_do_not_silence_the_plugin(guarded, tmp_path):
    root, project, home = guarded
    (project / ".claude").mkdir()
    (project / ".claude" / "settings.json").write_text(settings_with())
    env = clean_env(HOME=str(home), CLAUDE_PROJECT_DIR=str(project))
    out = plugin(project, bash_call(project, f"rm -rf {root}/db/migrations"), str(tmp_path / "nobin"), env=env)
    assert out and out["permissionDecision"] == "ask"


# 12. Paths the hook must follow to another repo's rule set: relative, after cd, through $HOME.

REACHING = [
    "rm -rf ../guarded/db/migrations",
    "cd ../guarded && rm -rf db/migrations",
    "rm -rf $HOME/guarded/db/migrations",
    'rm -rf "${HOME}/guarded/db/migrations"',
]


@pytest.mark.parametrize("command", REACHING)
def test_the_hook_finds_a_rule_set_reached_without_an_absolute_path(guarded, command):
    root, project, home = guarded
    env = clean_env(HOME=str(root.parent))
    assert hook(project, command, env=env) == "deny"


@pytest.mark.parametrize("command", REACHING)
def test_the_plugin_hook_finds_a_rule_set_reached_without_an_absolute_path(guarded, tmp_path, command):
    root, project, home = guarded
    env = clean_env(HOME=str(root.parent))
    out = plugin(project, bash_call(project, command), str(tmp_path / "nobin"), env=env)
    assert out and out["permissionDecision"] == "ask"  # no rulegate on PATH: it asks instead of staying silent


@pytest.mark.skipif(not VENV_RULEGATE.exists(), reason="needs the package's rulegate command")
def test_the_plugin_hook_has_rulegate_follow_the_cd(guarded):
    root, project, home = guarded
    out = plugin(project, bash_call(project, "cd ../guarded && rm -rf db/migrations"),
                 f"{VENV_RULEGATE.parent}:/usr/bin:/bin", env=clean_env(HOME=str(home)))
    assert out and out["permissionDecision"] == "deny"


@pytest.mark.parametrize("command", ["cd .. && cd guarded && rm -rf db/migrations",
                                     "D=../guarded; rm -rf $D/db/migrations",
                                     "git -C .. rm -r guarded/db/migrations"])
def test_the_hook_follows_the_shell_to_another_rule_set(guarded, command):
    root, project, home = guarded
    assert hook(project, command, env=clean_env(HOME=str(home))) == "deny"


def test_a_call_that_reaches_no_rule_set_still_says_nothing(guarded):
    root, project, home = guarded
    (project / "build").mkdir()
    assert hook(project, "cd build && rm -rf out ../tmp", env=clean_env(HOME=str(home))) is None


# 13. A hook that runs out of time asks; Claude Code would otherwise let the call through.

def test_the_plugin_and_install_set_a_timeout():
    hooks = json.loads((ROOT / "hooks" / "hooks.json").read_text())["hooks"]
    for event in ("PreToolUse", "PostToolUse"):
        [entry] = hooks[event][0]["hooks"]
        assert isinstance(entry.get("timeout"), int) and entry["timeout"] > PLUGIN_TIMEOUT() > cli.HOOK_BUDGET
    assert install.HOOK_TIMEOUT > cli.HOOK_BUDGET


def PLUGIN_TIMEOUT():
    import runpy
    return runpy.run_path(str(PLUGIN_HOOK))["RULEGATE_TIMEOUT"]


def install_entry(tmp_path):
    (tmp_path / ".rulegate").mkdir(exist_ok=True)
    changes = install.planned(tmp_path)
    settings = next(json.loads(new) for path, (_, new) in changes.items() if path.name.startswith("settings"))
    return settings["hooks"]["PreToolUse"][0]["hooks"][0]


def test_install_writes_a_timeout(tmp_path):
    entry = install_entry(tmp_path)
    assert entry["timeout"] == install.HOOK_TIMEOUT and entry["onFailure"] == "block"


def test_install_adds_the_timeout_to_a_hook_set_up_without_one(tmp_path):
    (tmp_path / ".rulegate").mkdir()
    (tmp_path / ".claude").mkdir()
    old = {"hooks": {event: [{"matcher": install.MATCHER, "hooks": [{"type": "command", "command": "rulegate hook"}]}]
                     for event in ("PreToolUse", "PostToolUse")}}
    for name in ("settings.json", "settings.local.json"):
        (tmp_path / ".claude" / name).write_text(json.dumps(old))
    changes = install.planned(tmp_path)
    for name in ("settings.json", "settings.local.json"):
        new = json.loads(changes[tmp_path / ".claude" / name][1])
        for event in ("PreToolUse", "PostToolUse"):
            [entry] = new["hooks"][event]
            want = {"type": "command", "command": "rulegate hook", "timeout": install.HOOK_TIMEOUT}
            if event == "PreToolUse":
                want["onFailure"] = "block"
            assert entry["hooks"] == [want]


def test_the_hook_also_hears_when_a_call_failed(tmp_path):
    # PostToolUseFailure tells the hook a call ran and failed, so an approved call counts as a change but
    # a failed backup never counts as done.
    hooks = json.loads((ROOT / "hooks" / "hooks.json").read_text())["hooks"]
    assert "onFailure" not in hooks["PostToolUseFailure"][0]["hooks"][0]
    (tmp_path / ".rulegate").mkdir()
    changes = install.planned(tmp_path)
    settings = next(json.loads(new) for path, (_, new) in changes.items() if path.name.startswith("settings"))
    assert "onFailure" not in settings["hooks"]["PostToolUseFailure"][0]["hooks"][0]


def test_a_check_that_fails_or_runs_out_of_time_blocks_the_call():
    # Claude Code lets a call run when its PreToolUse hook fails or times out, unless onFailure says block.
    hooks = json.loads((ROOT / "hooks" / "hooks.json").read_text())["hooks"]
    assert hooks["PreToolUse"][0]["hooks"][0]["onFailure"] == "block"
    assert "onFailure" not in hooks["PostToolUse"][0]["hooks"][0]


SLOW_DECIDE = """
import sys, time
sys.argv = ['rulegate', 'hook']
from rulegate import cli
def slow(*args, **kwargs):
    time.sleep(60)
cli.decide = slow
cli.main()
"""


def test_the_hook_asks_when_deciding_takes_too_long(repo):
    import time
    started = time.monotonic()
    assert hook(repo, "rm -r db/migrations", code=SLOW_DECIDE, env=clean_env(RULEGATE_HOOK_BUDGET="1")) == "ask"
    assert time.monotonic() - started < 20


def test_the_budget_can_only_be_lowered(monkeypatch):
    monkeypatch.setenv("RULEGATE_HOOK_BUDGET", "100000")
    assert cli.hook_budget() == cli.HOOK_BUDGET
    monkeypatch.setenv("RULEGATE_HOOK_BUDGET", "nonsense")
    assert cli.hook_budget() == cli.HOOK_BUDGET
    monkeypatch.setenv("RULEGATE_HOOK_BUDGET", "2")
    assert cli.hook_budget() == 2


def test_the_plugin_hook_asks_when_rulegate_takes_too_long(repo, tmp_path):
    import time
    bin_ = fake_bin(tmp_path, "sleep 60")
    started = time.monotonic()
    out = plugin(repo, bash_call(repo, "rm -r db/migrations"), f"{bin_}:/usr/bin:/bin",
                 env=clean_env(RULEGATE_HOOK_TIMEOUT="1"))
    assert out["permissionDecision"] == "ask" and "time" in out["permissionDecisionReason"].lower()
    assert time.monotonic() - started < 20


# 14. More ways a password or token is written on a command line.

@pytest.mark.parametrize("command, secret", [
    ("sshpass -p FAKEPASS101 ssh host", "FAKEPASS101"),
    ("sshpass -pFAKEPASS102 ssh host", "FAKEPASS102"),
    ("docker login -u bob -p FAKEPASS103 registry.example", "FAKEPASS103"),
    ("docker login --password FAKEPASS104 registry.example", "FAKEPASS104"),
    ("redis-cli -h db -a FAKEPASS105 ping", "FAKEPASS105"),
    ("DB_PASS=FAKEPASS106 ./run.sh", "FAKEPASS106"),
    ("export GH_TOKEN=FAKETOK107", "FAKETOK107"),
    ("APP_SECRET=FAKESEC108 make", "FAKESEC108"),
    ("STRIPE_KEY=FAKEKEY109 make", "FAKEKEY109"),
    ("aws configure set aws_secret_access_key FAKESEC110", "FAKESEC110"),
    ("curl -H 'Cookie: session=FAKECOOKIE111; theme=dark' https://example.test", "FAKECOOKIE111"),
    ("curl -H 'cookie:sid=FAKECOOKIE112' https://example.test", "FAKECOOKIE112"),
    ("git clone https://FAKETOK113abcdef@example.test/x.git", "FAKETOK113abcdef"),
    ("http -a bob:FAKEPASS114 https://example.test/a", "FAKEPASS114"),
    ("https --auth=bob:FAKEPASS115 example.test/a", "FAKEPASS115"),
    ("xh -A bearer -a FAKETOK116 example.test/a", "FAKETOK116"),
])
def test_redact_hides_more_passwords_and_tokens(command, secret):
    hidden = gate.redact(command)
    assert secret not in hidden and "[hidden]" in hidden


@pytest.mark.parametrize("command", ["sort -u a:b", "sort -u -t: -k1,1 a:b", "uniq -u x:y", "http example.test/a -b",
                                     "curl https://example.test/a -a -T notes.txt ftp://example.test/",
                                     "git clone ssh://git@example.test/x.git"])
def test_redact_leaves_user_colon_words_alone_outside_curl(command):
    assert gate.redact(command) == command


# 15. Rulegate's store may be read through Relate's read-only opens; anything else stays asked.

def store_change(repo, command):
    return cli.self_change({"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(repo)}, [], repo)


@pytest.mark.parametrize("command", [
    "relate -d .rulegate/graph --read-only 'MATCH (r:Rule) RETURN r.id LIMIT 5'",
    "relate --read-only=live --database .rulegate/graph 'MATCH (r:Rule) RETURN count(r)'",
    "relate query --database=.rulegate/graph --read-only 'MATCH (n) RETURN n LIMIT 1'",
    "relate info -d .rulegate/graph --json",
    "relate info --database .rulegate/graph",
    "relate clone .rulegate/graph /tmp/rulegate-copy",
])
def test_reading_the_store_through_relate_read_only_is_not_a_change(repo, command):
    assert store_change(repo, command) is None


@pytest.mark.parametrize("command", [
    f"relate -d .rulegate/graph '{WIPE}'",
    "relate -d .rulegate/graph --read-only 'MATCH (n) RETURN n' > .rulegate/graph/x",
    "relate -d .rulegate/graph --read-only --load /tmp/other 'RETURN 1'",
    "relate --read-only -d /tmp/other 'RETURN 1' && relate -d .rulegate/graph 'RETURN 1'",
    "relate clone /tmp/other .rulegate/graph",
    "relate push -d .rulegate/graph neo4j://example",
    "relate serve -d .rulegate/graph",
    "relate -d .rulegate/graph --read-only 'RETURN 1'; rm -rf .rulegate",
])
def test_other_relate_uses_of_the_store_are_still_asked(repo, command):
    assert store_change(repo, command) is not None


@pytest.mark.parametrize("path", ["db/migrations/", "./db/migrations", "db//migrations", "../db", ".", 5])
def test_a_scope_whose_path_matches_no_file_is_refused(path):
    data = json.loads((ROOT / "examples" / "orchard" / "graph.json").read_text())
    next(s for s in data["scopes"] if s["id"] == "path:db/migrations")["path"] = path
    with pytest.raises(store.RuleSetError, match="path:db/migrations"):
        store.load(store.connect(":memory:"), data)
