"""`rulegate install --agent claude-code`: add the hook and the MCP server to a project, after showing the change."""

import difflib
import json
import re
import shlex
import shutil
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import gate, store

# The Claude Code tools Rulegate reads: shell commands and the file tools. PowerShell and Monitor are
# left out (Rulegate cannot read what they touch, so it would ask about every call), as are MCP and
# web tools.
MATCHER = "Bash|Read|Write|Edit|MultiEdit|NotebookEdit|Grep|Glob"
# Seconds Claude Code gives the hook. It lets the call through when a hook runs out of time, so the
# hook's own budget (cli.HOOK_BUDGET) is shorter and it asks first.
HOOK_TIMEOUT = 30
NOT_ON_PATH = ("rulegate is not on PATH, so the hook goes in .claude/settings.local.json, which stays on this machine, "
               "and the MCP server is left out. Put rulegate on PATH and run install again to share both with the project.")


def command(*args: str) -> list[str]:
    """How Claude Code should start Rulegate: the rulegate on PATH if it is this one, else this Python."""
    found = shutil.which("rulegate")
    here = Path(sys.argv[0]).resolve() if sys.argv and sys.argv[0] else None
    if found and (here is None or Path(found).resolve() == here or here.name != "rulegate"):
        return ["rulegate", *args]
    return [sys.executable, "-m", "rulegate.cli", *args]


class InstallError(Exception):
    pass


# Settings that hold keys: everything under these keys, and any key whose name says it is secret.
HIDDEN_UNDER = {"env", "headers"}
SECRET_NAME = re.compile(r"key|token|secret|password", re.I)


def hidden(value: Any, inside: bool = False) -> Any:
    """A copy of a settings value fit to print: values under env, headers and secret-named keys are [hidden]."""
    if isinstance(value, dict):
        return {k: hidden(v, inside or k in HIDDEN_UNDER or bool(SECRET_NAME.search(k))) for k, v in value.items()}
    if isinstance(value, list):
        return [hidden(v, inside) for v in value]
    if inside:
        return "[hidden]"
    return gate.redact(value) if isinstance(value, str) else value


def indent_of(text: str) -> int | str:
    """The indentation a JSON file already uses (spaces or a tab), or two spaces."""
    for line in text.splitlines()[1:]:
        lead = line[:len(line) - len(line.lstrip())]
        if lead:
            return "\t" if lead.startswith("\t") else len(lead)
    return 2


def dump(data: dict, old_text: str) -> str:
    return json.dumps(data, indent=indent_of(old_text), ensure_ascii=False) + "\n"


def shown(text: str, indent_from: str) -> str:
    """A settings file's text with its keys hidden, to print."""
    if not text.strip():
        return ""
    try:
        return dump(hidden(json.loads(text)), indent_from)
    except ValueError:
        return "[not shown: the file is not valid JSON]\n"


def _parsed(path, text):
    """A settings file's JSON object. A file that is not one is left alone and reported, never replaced."""
    if not text.strip():
        return {}
    try:
        data = json.loads(text)
    except json.JSONDecodeError as error:
        raise InstallError(f"{path} is not valid JSON (line {error.lineno}); fix it by hand, then run install again.") from None
    if not isinstance(data, dict):
        raise InstallError(f"{path} is not a JSON object; fix it by hand, then run install again.")
    return data


def _text(path: Path) -> str:
    """What a settings file holds, or "" when it is not there."""
    try:
        return path.read_text(encoding="utf-8") if path.exists() else ""
    except (OSError, UnicodeDecodeError) as error:
        raise InstallError(f"{path} could not be read ({error}); fix it by hand, then run install again.") from None


def runs_rulegate(hook_command: object) -> bool:
    """True for a hook command that runs `rulegate hook` (or `python -m rulegate.cli hook`), however it is started. A
    command that only has the two words in its path (~/rulegate/.claude/hooks/format.sh) is somebody else's hook."""
    try:
        words = shlex.split(str(hook_command))
    except ValueError:
        return False
    return any(words[at + 1] == "hook" and (Path(word).name == "rulegate" or (
        word == "rulegate.cli" and words[at - 1:at] == ["-m"])) for at, word in enumerate(words[:-1]))


def planned(root: Path) -> dict[Path, tuple[str, str]]:
    """The files to change: {path: (old text, new text)}. Leaves anything already there in place.

    With rulegate on PATH the hook and the MCP server go in the project's shared
    files. Without it they would name this machine's Python by its full path, so
    the hook goes in the local settings file and the MCP server is left out.
    """
    root = Path(root)
    hook_command = command("hook")
    shared = hook_command[0] == "rulegate"
    hook = shlex.join(hook_command)
    files = [root / ".claude" / "settings.json", root / ".claude" / "settings.local.json"]
    settings_path = files[0] if shared else files[1]
    texts = {path: _text(path) for path in files}
    parsed = {path: _parsed(path, texts[path]) for path in files}
    settings = parsed[settings_path]
    # PreToolUse decides; PostToolUse and PostToolUseFailure note that a call ran and whether it worked,
    # so only a step that worked counts as done.
    for path in files:
        if not isinstance(parsed[path].get("hooks", {}), dict):
            raise InstallError(f"{path}: \"hooks\" is not an object; fix it by hand, then run install again.")
    had_hooks = "hooks" in settings
    touched = {settings_path}
    settings.setdefault("hooks", {})
    for event in ("PreToolUse", "PostToolUse", "PostToolUseFailure"):
        for path in files:
            if not isinstance(parsed[path].get("hooks", {}).get(event, []), list):
                raise InstallError(f"{path}: hooks.{event} is not a list; fix it by hand, then run install again.")
        ours = [(path, h) for path in files
                for entry in parsed[path].get("hooks", {}).get(event, []) if isinstance(entry, dict)
                for h in (entry.get("hooks") if isinstance(entry.get("hooks"), list) else [])
                if isinstance(h, dict) and runs_rulegate(h.get("command", ""))]
        present = bool(ours)
        for path, h in ours:
            if "timeout" not in h:  # set up before the hook had a timeout: Claude Code's default is far longer
                h["timeout"] = HOOK_TIMEOUT
                touched.add(path)
            if event == "PreToolUse" and "onFailure" not in h:  # a hook that fails or times out blocks the call
                h["onFailure"] = "block"
                touched.add(path)
        if not present:
            entry = {"type": "command", "command": hook, "timeout": HOOK_TIMEOUT}
            if event == "PreToolUse":
                entry["onFailure"] = "block"
            settings["hooks"].setdefault(event, []).append({"matcher": MATCHER, "hooks": [entry]})
    if not settings["hooks"] and not had_hooks:
        settings.pop("hooks")
    changes = {path: (texts[path], dump(parsed[path], texts[path])) for path in files if path in touched}
    if shared:
        mcp_path = root / ".mcp.json"
        old_mcp = _text(mcp_path)
        mcp = _parsed(mcp_path, old_mcp)
        program, *args = command("mcp")
        if not isinstance(mcp.setdefault("mcpServers", {}), dict):
            raise InstallError(f"{mcp_path}: \"mcpServers\" is not an object; fix it by hand, then run install again.")
        mcp["mcpServers"].setdefault("rulegate", {"command": program, "args": args})
        changes[mcp_path] = (old_mcp, dump(mcp, old_mcp))
    return changes


def run(root: Path, yes: bool = False, ask: Callable[[str], str] = input, out: Callable[[str], object] = print) -> bool:
    """Show the change, ask, then write. Returns True if anything was written."""
    root = Path(root).resolve()
    if not (root / ".rulegate").is_dir():
        out("No .rulegate folder here. Run: rulegate init --rules <file>")
        return False
    try:
        changes = {path: texts for path, texts in planned(root).items() if texts[0] != texts[1]}
    except InstallError as error:
        out(f"{error} Nothing written.")
        return False
    shared = command("hook")[0] == "rulegate"
    if not changes:
        out("Already installed: the hook and the MCP server are in place." if shared else
            "Already installed: the hook is in .claude/settings.local.json. " + NOT_ON_PATH.split(". ", 1)[1])
        return False
    if not shared:
        out(NOT_ON_PATH)
    for path, (old, new) in changes.items():
        name = str(path.relative_to(root))
        # Both sides are written out the same way with keys hidden, so the diff shows only what install adds.
        old, new = shown(old, old), shown(new, old)
        out("".join(difflib.unified_diff(old.splitlines(True), new.splitlines(True),
                                         fromfile=name if old else "/dev/null", tofile=name)).rstrip())
    out("The hook only denies or asks; it never approves a tool call. The MCP server reads the store and never writes.")
    if not yes and ask("Write these changes? [y/N] ").strip().lower() not in {"y", "yes"}:
        out("Nothing written.")
        return False
    for path, (_, new) in changes.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        store.write_whole(path, new)
    out("Written. Restart Claude Code in this folder to pick them up.")
    return True
