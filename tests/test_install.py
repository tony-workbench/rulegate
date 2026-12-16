"""rulegate install shows its change, asks, keeps what is there, and adds itself once."""

import json

import pytest

from rulegate import install, store


@pytest.fixture(autouse=True)
def on_path(monkeypatch):
    """Rulegate on PATH, as after pip install; one test takes it away."""
    monkeypatch.setattr(install, "command", lambda *args: ["rulegate", *args])


def project(tmp_path):
    (tmp_path / ".rulegate").mkdir()
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "settings.json").write_text(json.dumps({"permissions": {"allow": ["Bash(ls:*)"]}}))
    return tmp_path


def test_no_means_nothing_written(tmp_path):
    root, shown = project(tmp_path), []
    assert not install.run(root, ask=lambda _: "n", out=shown.append)
    assert "PreToolUse" in "\n".join(shown) and "rulegate" in "\n".join(shown)
    assert "hooks" not in json.loads((root / ".claude" / "settings.json").read_text())
    assert not (root / ".mcp.json").exists()


def test_yes_adds_hook_and_server_and_keeps_settings(tmp_path):
    root = project(tmp_path)
    assert install.run(root, ask=lambda _: "y", out=lambda _: None)
    settings = json.loads((root / ".claude" / "settings.json").read_text())
    assert settings["permissions"] == {"allow": ["Bash(ls:*)"]}
    for event in ("PreToolUse", "PostToolUse"):
        [entry] = settings["hooks"][event]
        assert "Bash" in entry["matcher"] and entry["hooks"][0]["command"].endswith("hook")
    server = json.loads((root / ".mcp.json").read_text())["mcpServers"]["rulegate"]
    assert server["args"][-1] == "mcp"
    shown = []
    assert not install.run(root, ask=lambda _: "y", out=shown.append)
    assert shown == ["Already installed: the hook and the MCP server are in place."]


def test_needs_a_rule_store(tmp_path):
    shown = []
    assert not install.run(tmp_path, ask=lambda _: "y", out=shown.append)
    assert "rulegate init" in shown[0]


@pytest.mark.parametrize("name, text", [
    (".claude/settings.json", '{"permissions": {"allow": ["Bash(ls:*)"],}'),
    (".claude/settings.json", '["not", "an", "object"]'),
    (".claude/settings.json", '{"hooks": ["old"]}'),
    (".claude/settings.json", '{"hooks": {"PreToolUse": {"matcher": "Bash"}}}'),
    (".mcp.json", '{"mcpServers": []}'),
])
def test_a_settings_file_it_cannot_read_is_left_alone(tmp_path, name, text):
    root, shown = project(tmp_path), []
    (root / name).write_text(text)
    assert not install.run(root, ask=lambda _: "y", out=shown.append)
    assert (root / name).read_text() == text and "Nothing written." in shown[-1]
    assert name == ".mcp.json" or not (root / ".mcp.json").exists()


def test_without_rulegate_on_path_the_hook_stays_on_this_machine(tmp_path, monkeypatch):
    monkeypatch.setattr(install, "command", lambda *args: ["/somewhere/python", "-m", "rulegate.cli", *args])
    root, shown = project(tmp_path), []
    assert install.run(root, ask=lambda _: "y", out=shown.append)
    assert "hooks" not in json.loads((root / ".claude" / "settings.json").read_text())
    local = json.loads((root / ".claude" / "settings.local.json").read_text())
    assert local["hooks"]["PreToolUse"][0]["hooks"][0]["command"].startswith("/somewhere/python")
    assert not (root / ".mcp.json").exists() and "not on PATH" in shown[0]
    monkeypatch.setattr(install, "command", lambda *args: ["rulegate", *args])
    assert install.run(root, ask=lambda _: "y", out=lambda _: None)
    assert "hooks" not in json.loads((root / ".claude" / "settings.json").read_text()), "the hook was added twice"
    assert (root / ".mcp.json").exists()


def test_the_hook_sees_the_tools_it_reads_and_only_those():
    tools = install.MATCHER.split("|")
    for tool in ("Bash", "Read", "Write", "Edit", "MultiEdit", "NotebookEdit", "Grep", "Glob"):
        assert tool in tools
    for tool in ("PowerShell", "Monitor"):  # it cannot read them, so it would ask about every call
        assert tool not in tools


def test_the_shown_change_hides_other_servers_keys_and_the_file_keeps_its_indentation(tmp_path, capsys):
    root = project(tmp_path)
    token, header, named = "FAKE-tok-1234567890", "FAKE-hdr-0987654321", "FAKE-named-555"
    (root / ".mcp.json").write_text(json.dumps({"mcpServers": {"other": {
        "command": "x", "args": [f"--api-key={named}"], "env": {"API_TOKEN": token},
        "headers": {"Authorization": f"Bearer {header}"}, "clientSecret": named}}}, indent=4) + "\n")
    assert install.run(root, yes=True)
    printed = capsys.readouterr().out
    assert token not in printed and header not in printed and named not in printed
    assert "[hidden]" in printed and "rulegate" in printed
    written = (root / ".mcp.json").read_text()
    assert written.splitlines()[1].startswith("    \"mcpServers\"")  # four spaces, as the file had
    other = json.loads(written)["mcpServers"]["other"]
    assert other["env"]["API_TOKEN"] == token and other["headers"]["Authorization"] == f"Bearer {header}"


def test_a_settings_file_behind_a_link_stays_a_link_and_is_written_whole(tmp_path, monkeypatch):
    root = project(tmp_path)
    kept = tmp_path / "dotfiles" / "settings.json"
    kept.parent.mkdir()
    link = root / ".claude" / "settings.json"
    link.replace(kept)
    kept.chmod(0o600)
    link.symlink_to(kept)
    assert install.run(root, ask=lambda _: "y", out=lambda _: None)
    assert link.is_symlink() and "PreToolUse" in kept.read_text() and kept.stat().st_mode & 0o777 == 0o600
    assert [p.name for p in kept.parent.iterdir()] == ["settings.json"]

    before = kept.read_text()

    def full_disk(*_):
        raise OSError("No space left on device")

    monkeypatch.setattr(store.os, "replace", full_disk)
    with pytest.raises(OSError, match="No space"):
        store.write_whole(link, "half")
    assert kept.read_text() == before and [p.name for p in kept.parent.iterdir()] == ["settings.json"]
