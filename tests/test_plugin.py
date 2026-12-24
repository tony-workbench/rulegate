"""The Claude Code plugin: its manifests agree with the package, and its hook never approves."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from rulegate import install

ROOT = Path(__file__).parent.parent
HOOK = ROOT / "hooks" / "plugin_hook.py"
EXAMPLE = ROOT / "examples" / "orchard" / "graph.json"


def test_the_manifests_agree_with_the_package():
    plugin = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text())
    market = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text())
    version = next(line.split('"')[1] for line in (ROOT / "pyproject.toml").read_text().splitlines() if line.startswith("version"))
    [entry] = market["plugins"]
    assert plugin["name"] == entry["name"] == "rulegate" and entry["source"] == "./"
    assert plugin["version"] == entry["version"] == version
    assert plugin["license"] == entry["license"] == "PolyForm-Strict-1.0.0"
    hooks = json.loads((ROOT / "hooks" / "hooks.json").read_text())["hooks"]
    for event in ("PreToolUse", "PostToolUse"):
        [group] = hooks[event]
        assert group["matcher"] == install.MATCHER  # the same tools as `rulegate install`
        assert "${CLAUDE_PLUGIN_ROOT}/hooks/plugin_hook.py" in group["hooks"][0]["command"]


def run(cwd, path, event="PreToolUse", command="rm src/app.py"):
    import tempfile

    call = {"hook_event_name": event, "tool_name": "Bash", "tool_input": {"command": command},
            "cwd": str(cwd), "session_id": "plugin", "tool_use_id": "t1"}
    # No project folder from the session running the tests, and an empty home folder, so only the test's settings count.
    env = {k: v for k, v in os.environ.items() if k != "CLAUDE_PROJECT_DIR"}
    done = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(call), capture_output=True, text=True,
                          env={**env, "PATH": path, "HOME": tempfile.mkdtemp(prefix="rulegate-home-")}, cwd=cwd,
                          timeout=120)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout) if done.stdout.strip() else None


def with_rules(tmp_path):
    subprocess.run([sys.executable, "-m", "rulegate.cli", "init", "--rules", str(EXAMPLE)], cwd=tmp_path, check=True,
                   capture_output=True)
    return tmp_path


def test_no_rule_set_means_the_hook_says_nothing(tmp_path):
    assert run(tmp_path, os.environ["PATH"]) is None


def test_with_a_rule_set_the_plugin_hook_gives_rulegates_answer(tmp_path):
    if not shutil.which("rulegate"):
        pytest.skip("needs rulegate on PATH, as after pip install")
    out = run(with_rules(tmp_path), os.environ["PATH"])
    decision = out["hookSpecificOutput"]
    assert decision["permissionDecision"] == "deny" and "back it up" in decision["permissionDecisionReason"]
    assert run(tmp_path, os.environ["PATH"], command="ls") is None  # allowed: says nothing, never "allow"


def test_without_the_rulegate_command_it_asks_and_never_lets_the_call_through_unchecked(tmp_path):
    root = with_rules(tmp_path)
    empty = tmp_path / "bin"
    empty.mkdir()
    out = run(root, str(empty))
    assert out["hookSpecificOutput"]["permissionDecision"] == "ask"
    assert "pip install" in out["hookSpecificOutput"]["permissionDecisionReason"]
    assert run(root, str(empty), event="PostToolUse") is None  # after the call there is nothing to stop


def test_a_project_set_up_by_rulegate_install_is_not_checked_twice(tmp_path):
    root = with_rules(tmp_path)
    (root / ".claude").mkdir()
    (root / ".claude" / "settings.json").write_text(json.dumps({"hooks": {"PreToolUse": [
        {"matcher": install.MATCHER, "hooks": [{"type": "command", "command": "rulegate hook"}]}]}}))
    # A rulegate that fails if it is run: the project's own hook runs it, so the plugin must not.
    fake = tmp_path / "fakebin"
    fake.mkdir()
    (fake / "rulegate").write_text("#!/bin/sh\nexit 1\n")
    (fake / "rulegate").chmod(0o755)
    assert run(root, f"{fake}:/usr/bin:/bin") is None


def test_the_plugin_never_writes_allow():
    text = HOOK.read_text()
    assert '"allow"' not in text and "'allow'" not in text


def test_the_check_command_shows_a_decision_and_never_runs_the_command():
    text = (ROOT / "commands" / "check.md").read_text()
    head = text.split("---")[1]
    assert "description:" in head and "argument-hint:" in head
    assert "$ARGUMENTS" in text and "rulegate check" in text and "Never run the command itself" in text


MCP_WRAPPER = ROOT / "hooks" / "plugin_mcp.py"
HANDSHAKE = [{"jsonrpc": "2.0", "id": 0, "method": "initialize",
              "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "0"}}},
             {"jsonrpc": "2.0", "method": "notifications/initialized"},
             {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
             {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "rulegate_status", "arguments": {}}}]


def talk(command, cwd, path):
    """Send the handshake, a tool list and a status call; return the replies by id."""
    done = subprocess.run(command, cwd=cwd, input="".join(json.dumps(m) + "\n" for m in HANDSHAKE),
                          capture_output=True, text=True, timeout=60, env={**os.environ, "PATH": path})
    assert done.returncode == 0, done.stderr
    return {m["id"]: m for m in map(json.loads, done.stdout.splitlines())}


def test_the_plugin_starts_its_mcp_server_through_the_wrapper():
    plugin = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text())
    server = plugin["mcpServers"]["rulegate"]
    assert server["command"] == "python3" and server["args"] == ["${CLAUDE_PLUGIN_ROOT}/hooks/plugin_mcp.py"]


def test_without_rulegate_installed_the_mcp_server_starts_and_says_how_to_install(tmp_path):
    empty = tmp_path / "bin"
    empty.mkdir()
    replies = talk([sys.executable, str(MCP_WRAPPER)], tmp_path, str(empty))
    assert replies[0]["result"]["serverInfo"]["name"] == "rulegate"
    assert [t["name"] for t in replies[1]["result"]["tools"]] == ["rulegate_status"]
    text = replies[2]["result"]["content"][0]["text"]
    assert "not on PATH" in text and "pip install" in text


def test_rulegate_mcp_with_no_rule_set_starts_and_says_to_run_init(tmp_path):
    # `rulegate mcp` in a folder with no .rulegate, as Claude Code starts it: a server that says what is missing.
    replies = talk([sys.executable, "-m", "rulegate.cli", "mcp"], tmp_path, os.environ["PATH"])
    assert [t["name"] for t in replies[1]["result"]["tools"]] == ["rulegate_status"]
    assert "rulegate init" in replies[2]["result"]["content"][0]["text"]


def test_rulegate_mcp_without_relate_starts_and_says_to_install_it(tmp_path):
    root = with_rules(tmp_path)
    empty = tmp_path / "bin"
    empty.mkdir()
    replies = talk([sys.executable, "-m", "rulegate.cli", "mcp"], root, str(empty))
    assert "needs the relate command" in replies[2]["result"]["content"][0]["text"]


def test_the_status_server_answers_bad_messages_and_unknown_tools():
    import io

    from rulegate import mcp_status

    out = io.StringIO()
    mcp_status.serve("why", ["{not json\n", "[1]\n", json.dumps({"jsonrpc": "2.0", "id": 3, "method": "ping"}) + "\n",
                             json.dumps({"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "rules_for_path"}}) + "\n",
                             json.dumps({"jsonrpc": "2.0", "id": 5, "method": "resources/list"}) + "\n"], out)
    replies = [json.loads(line) for line in out.getvalue().splitlines()]
    assert [r.get("error", {}).get("code") for r in replies] == [-32700, -32600, None, -32602, -32601]
    assert replies[2]["result"] == {}


def test_with_rulegate_installed_the_wrapper_hands_over_to_rulegate_mcp(tmp_path):
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "rulegate").write_text("#!/bin/sh\necho \"ran: $*\"\n")
    (fake / "rulegate").chmod(0o755)
    done = subprocess.run([sys.executable, str(MCP_WRAPPER)], input="", capture_output=True, text=True, timeout=60,
                          env={**os.environ, "PATH": f"{fake}:/usr/bin:/bin"})
    assert done.stdout.strip() == "ran: mcp"


def test_a_word_too_long_for_a_file_name_does_not_make_the_plugin_hook_fail(tmp_path):
    import importlib.util
    spec = importlib.util.spec_from_file_location("plugin_hook", Path(__file__).parent.parent / "hooks" / "plugin_hook.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    (tmp_path / ".rulegate").mkdir()
    call = {"cwd": str(tmp_path), "tool_input": {"command": f"echo /{'A' * 300} | base64 -d > scratch/logo.png"}}
    assert module.rule_set_roots(call) == [tmp_path.resolve()]
