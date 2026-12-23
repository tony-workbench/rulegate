"""The guide's uses of the relate command (docs/guide.md): the rulegate-check extension, the agent skill, `relate info` and `--param`."""

import hashlib
import os
import re
import shlex
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
import relate

from rulegate import classify, gate

pytestmark = pytest.mark.skipif(not shutil.which("relate"), reason="needs the relate command")

ROOT = Path(__file__).parent.parent
PACKAGE = ROOT / "relate-extension" / "rulegate-check"
ORCHARD = ROOT / "examples" / "orchard"


@pytest.fixture
def run(tmp_path):
    # Its own home and config folders, so nothing is installed into the user's own setup; telemetry
    # off, since a fresh config folder would otherwise turn it on; this Python first on PATH, so the
    # extension imports this rulegate.
    (tmp_path / "home").mkdir()
    env = {**os.environ, "HOME": str(tmp_path / "home"), "XDG_CONFIG_HOME": str(tmp_path / "config"),
           "RELATE_TELEMETRY": "off", "PATH": f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}"}

    def run(*args):
        return subprocess.run(["relate", *args], env=env, cwd=ROOT, capture_output=True, text=True, timeout=60)
    return run


def expected(store, command):
    """What Rulegate's own classifier and gate say about `command`, in the extension's one-line form."""
    db = relate.connect(str(store), read_only=True)
    root = str(ORCHARD / "files")
    call = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": root}
    verdicts = [gate.check(db, action) for action in classify.classify(db, call, root)]
    return [" ; ".join(" | ".join(line.strip() for line in v.explain().splitlines()) for v in verdicts)]


def test_the_extension_checks_an_action_against_a_store_and_changes_nothing(run, tmp_path):
    checked = run("extension", "check", str(PACKAGE))
    assert checked.returncode == 0, checked.stdout + checked.stderr
    installed = run("extension", "install", "rulegate-check", "--from", str(PACKAGE))
    assert installed.returncode == 0, installed.stderr
    store = tmp_path / "store.rl"
    shutil.copy(ORCHARD / "store.rl", store)
    before = hashlib.sha256(store.read_bytes()).hexdigest()
    for command, head in [("git rm -r data/orders", "BLOCK: delete.recursive data/orders"),
                          ("rm -rf node_modules", "ALLOW: delete.recursive node_modules"),
                          ("rm -rf src", "DO FIRST: delete.recursive src"),
                          # One verdict for each action, on the one line the host prints, apart.
                          ("rm -rf node_modules && rm -rf src", "ALLOW: delete.recursive node_modules")]:
        result = run("run", "rulegate-check", command, "--root", str(ORCHARD / "files"), "-d", str(store))
        assert result.returncode == 0, result.stderr
        lines = result.stdout.strip().splitlines()
        assert lines[0].startswith(head + " | ")
        assert lines == expected(store, command)
        assert lines[0].count(" ; ") == command.count("&&")
    assert hashlib.sha256(store.read_bytes()).hexdigest() == before


def test_the_extension_says_when_the_command_is_missing(run, tmp_path):
    assert run("extension", "install", "rulegate-check", "--from", str(PACKAGE)).returncode == 0
    store = tmp_path / "store.rl"
    shutil.copy(ORCHARD / "store.rl", store)
    result = run("run", "rulegate-check", "-d", str(store))
    assert result.returncode != 0


def section(title):
    return (ROOT / "docs" / "guide.md").read_text().split(f"## {title}\n", 1)[1].split("\n## ", 1)[0]


def blocks(text, tag):
    return [textwrap.dedent(block).strip() for block in re.findall(rf"^[ \t]*```{tag}\n(.*?)^[ \t]*```", text, re.S | re.M)]


def test_the_readme_extension_steps_give_the_output_it_shows(run, tmp_path):
    text = section("Check from the relate command")
    install, check = blocks(text, "sh-home")[0].splitlines()
    assert run(*shlex.split(install)[1:]).returncode == 0
    store = tmp_path / "store.rl"
    shutil.copy(ORCHARD / "store.rl", store)
    args = [str(store) if arg == "examples/orchard/store.rl" else arg for arg in shlex.split(check)[1:]]
    assert str(store) in args
    assert run(*args).stdout.strip() == blocks(text, "text")[0]


def test_the_agent_skill_installs_for_claude_code_into_the_home_folder_and_comes_out(run, tmp_path):
    step = blocks(section("Use it on your own repository"), "sh-home")[0]
    (tmp_path / "home" / ".claude").mkdir()
    assert run(*shlex.split(step)[1:]).returncode == 0
    skill = tmp_path / "home" / ".claude" / "skills" / "relate" / "SKILL.md"
    assert "Cypher" in skill.read_text()
    assert run("skill", "remove", "--agent", "claude-code").returncode == 0
    assert not skill.exists()


def test_relate_info_shows_the_lines_the_readme_quotes(run):
    # The checkpoint number changes with every rebuild of the store; the counts must not.
    lsn = lambda line: re.sub(r"LSN \d+", "LSN n", line)  # noqa: E731
    shown = blocks(section("Where the data lives"), "text")[0]
    info = run("info", "-d", "examples/orchard/store.rl")
    assert info.returncode == 0
    lines = [lsn(line) for line in info.stdout.splitlines()]
    for line in shown.splitlines():
        assert line.strip() == "..." or lsn(line) in lines, f"relate info no longer prints: {line}"


def test_the_readme_relate_queries_bind_values_with_param_and_answer(run, tmp_path):
    store = tmp_path / "store.rl"
    shutil.copy(ORCHARD / "store.rl", store)
    for line in blocks(section("Where the data lives"), "sh-relate")[0].splitlines():
        args = [str(store) if arg == "examples/orchard/store.rl" else arg for arg in shlex.split(line)]
        assert "--param" in args or not re.search(r"\{\w+: '", line), f"a value pasted into Cypher: {line}"
        result = run(*args[1:])
        assert result.returncode == 0 and "|" in result.stdout, result.stderr
