"""The plugin's hook: hands the call to `rulegate hook`, the same hook `rulegate install` sets up.

Standard library only, so it runs before Rulegate is installed. It never approves a call:
- the session's own settings (the project's .claude/settings.json and settings.local.json, and
  ~/.claude/settings.json, merged as Claude Code merges them) already run `rulegate hook` on this
  call (from `rulegate install`): says nothing, so the call is not checked twice;
- `rulegate` on PATH: hands it the call. It finds the rule sets the call reaches (it follows cd,
  variables and relative paths) and says nothing when there are none;
- no `rulegate` on PATH but a rule set for the call: asks, and says how to install it. The rule sets
  are the one at or above the call's folder (else at or above CLAUDE_PROJECT_DIR) and the one above
  every path the call names, absolute, relative or through $HOME;
- any failure here or in `rulegate hook`, or `rulegate hook` taking longer than RULEGATE_TIMEOUT: asks.
"""

import sys

TYPE_CHECKING = False  # as in typing, without importing it
if TYPE_CHECKING:
    from pathlib import Path

# Written out by hand so it can be printed even when no module can be imported.
FAILED = ('{"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "ask", '
          '"permissionDecisionReason": "Rulegate could not check this call: %s"}}')
# Seconds `rulegate hook` may take: more than its own budget (20), less than the timeout in hooks.json (30).
RULEGATE_TIMEOUT = 25
ABSOLUTE_PATH = r"""(?:^|[\s'"=:(,])((?:/|~/)[^\s'";|&()<>`,]*)"""
WORD = r"""[^\s'";|&()<>`]+"""
PATH_FIELDS = ("command", "file_path", "notebook_path", "path")


def rule_set_root(start: str) -> "Path | None":
    import os
    from pathlib import Path

    path = os.path.abspath(os.path.expanduser(start))
    path = path if len(path) <= 4096 else path[:4096].rpartition("/")[0]  # nothing below this can be on disk
    here = Path(os.path.realpath(path))  # os.path never raises for a name that is too long
    return next((p for p in (here, *here.parents) if os.path.isdir(p / ".rulegate")), None)


def named_paths(call: dict) -> list:
    """Every path a call names, read word by word: absolute, relative to its folder, or through $HOME."""
    import os
    import re

    cwd = call.get("cwd") or os.getcwd()
    home = os.path.expanduser("~")
    found = []
    tool_input = call.get("tool_input")
    for key, value in tool_input.items() if isinstance(tool_input, dict) else []:
        if not isinstance(value, str):
            continue
        found += re.findall(ABSOLUTE_PATH, value)
        if key not in PATH_FIELDS:
            continue
        for word in re.findall(WORD, value):
            word = re.sub(r"\$(?:HOME\b|\{HOME\})", lambda _: home, word.split("=")[-1])
            if word in (".", "..", "~") or "/" in word:
                found.append(os.path.normpath(os.path.join(cwd, os.path.expanduser(word))))
    return found


def rule_set_roots(call: dict) -> list:
    """The rule sets for a call, found the way `rulegate hook` finds them, without its shell reader."""
    import os

    roots = []
    root = rule_set_root(call.get("cwd") or ".")
    project = os.environ.get("CLAUDE_PROJECT_DIR")
    if not root and project:
        root = rule_set_root(project)
    if root:
        roots.append(root)
    for path in named_paths(call):
        found = rule_set_root(path)
        if found and found not in roots:
            roots.append(found)
    return roots


def missing_rule_set(call: dict) -> "str | None":
    """A reason to ask when a call reaches no rule set but one should be there, as `rulegate hook` checks
    it (cli.missing_store): the session was checked against a rule set at or above the call's folder
    that is gone (rulegate hook lists those, by session, in the temp folder's rulegate-seen). A
    repository whose .gitignore lists .rulegate but that has no store is left alone (a fresh clone).
    None otherwise."""
    import hashlib
    import os
    import tempfile
    from pathlib import Path

    seen = Path(tempfile.gettempdir()) / "rulegate-seen" / hashlib.sha256(
        str(call.get("session_id") or "default").encode()).hexdigest()[:24]
    try:
        roots = [Path(r) for r in seen.read_text().splitlines()] if seen.is_file() else []
    except OSError:
        roots = []
    folders = [call.get("cwd") or os.getcwd()] + ([os.environ["CLAUDE_PROJECT_DIR"]]
                                                  if os.environ.get("CLAUDE_PROJECT_DIR") else [])
    for folder in folders:
        try:
            here = Path(folder).expanduser().resolve()
        except OSError:
            continue
        for root in roots:
            if (here == root or root in here.parents) and not (root / ".rulegate").is_dir():
                return (f"Rulegate checked this session against the rules in {root}/.rulegate, and they are gone; "
                        "the owner decides. Put them back (git stash pop) or run: rulegate init --rules <file>")
    return None


def session_project(call: dict) -> "Path":
    """The project Claude Code loads settings from: CLAUDE_PROJECT_DIR, else the repository of the call's folder."""
    import os
    from pathlib import Path

    if os.environ.get("CLAUDE_PROJECT_DIR"):
        return Path(os.environ["CLAUDE_PROJECT_DIR"]).expanduser().resolve()
    here = Path(call.get("cwd") or ".").expanduser().resolve()
    return next((p for p in (here, *here.parents) if (p / ".git").exists()), here)


def runs_rulegate_hook(command: object) -> bool:
    """True when a hook command runs `rulegate hook` (or `python -m rulegate.cli hook`) and that program is there."""
    import os
    import shlex
    import shutil

    try:
        words = shlex.split(command) if isinstance(command, str) else []
    except ValueError:
        return False
    if len(words) == 2 and os.path.basename(words[0]) == "rulegate" and words[1] == "hook":
        return bool(shutil.which(words[0]))
    if len(words) == 4 and words[1:] == ["-m", "rulegate.cli", "hook"]:
        return bool(shutil.which(words[0]))
    return False


def matcher_covers(matcher: object, tool: "str | None") -> bool:
    """Claude Code's matcher: empty or * is every tool; letters and | or , list exact names; else a regex."""
    import re

    if matcher in (None, "", "*"):
        return True
    if not isinstance(matcher, str):
        return False
    if re.fullmatch(r"[A-Za-z0-9_\- ,|]*", matcher):
        return tool in {name.strip() for name in re.split(r"[|,]", matcher)}
    try:
        return re.search(matcher, tool or "") is not None
    except re.error:
        return False


def installed_for_session(call: dict, event: str) -> bool:
    """True when the session's merged settings run `rulegate hook` for this event and tool."""
    import json
    from pathlib import Path

    project = session_project(call)
    files = [Path.home() / ".claude" / "settings.json", project / ".claude" / "settings.json",
             project / ".claude" / "settings.local.json"]  # lowest precedence first
    settings = []
    for path in files:
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            settings.append(data)
    disabled = False
    for data in settings:
        if "disableAllHooks" in data:
            disabled = data["disableAllHooks"] is True
    if disabled:
        return False
    tool = call.get("tool_name")
    for data in settings:
        hooks = data.get("hooks")
        entries = hooks.get(event) if isinstance(hooks, dict) else None
        for entry in entries if isinstance(entries, list) else []:
            if not isinstance(entry, dict) or not matcher_covers(entry.get("matcher"), tool):
                continue
            for hook in entry.get("hooks") if isinstance(entry.get("hooks"), list) else []:
                if isinstance(hook, dict) and hook.get("type") == "command" and runs_rulegate_hook(hook.get("command")):
                    return True
    return False


# The events after a call ran; there is nothing to stop then.
AFTER = ("PostToolUse", "PostToolUseFailure")


def timeout() -> float:
    """RULEGATE_TIMEOUT, or less when RULEGATE_HOOK_TIMEOUT asks for less (never more)."""
    import os

    try:
        value = float(os.environ.get("RULEGATE_HOOK_TIMEOUT", ""))
    except ValueError:
        return RULEGATE_TIMEOUT
    return value if 0 < value < RULEGATE_TIMEOUT else RULEGATE_TIMEOUT


def ask(reason: str) -> None:
    import json

    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse", "permissionDecision": "ask", "permissionDecisionReason": reason}}))


def main(raw: str, state: dict) -> None:
    import json
    import shutil
    import subprocess

    call = json.loads(raw)
    if not isinstance(call, dict):
        raise ValueError("the call is not a JSON object")
    event = state["event"] = call.get("hook_event_name")
    if installed_for_session(call, event):
        return
    program = shutil.which("rulegate")
    if program is None:
        if event not in AFTER and rule_set_roots(call):
            ask("This project has a Rulegate rule set, but the rulegate command is not on PATH, so the call was not "
                "checked. Install it: pip install git+https://github.com/tony-workbench/rulegate")
        elif event not in AFTER and missing_rule_set(call):
            ask(missing_rule_set(call))
        return
    limit = timeout()
    try:
        done = subprocess.run([program, "hook"], input=raw, capture_output=True, text=True, timeout=limit)
    except subprocess.TimeoutExpired:
        if event not in AFTER:
            ask(f"Rulegate could not check this call in time: rulegate hook took longer than {limit:g} seconds.")
        return
    sys.stderr.write(done.stderr)
    if event in AFTER:
        return
    if done.returncode != 0:
        ask(f"Rulegate could not check this call: rulegate hook ended with exit code {done.returncode}.")
        return
    if done.stdout.strip():
        json.loads(done.stdout)  # an answer that is not JSON would let the call through
    sys.stdout.write(done.stdout)


def run() -> int:
    state = {"event": None}
    try:
        main(sys.stdin.read(), state)
    except BaseException as error:
        if state["event"] in AFTER:
            return 0  # the call has already run; there is nothing to stop
        reason = "".join(c for c in f"{type(error).__name__}: {error}" if c.isalnum() or c in " .,:_-()/")
        try:
            sys.stdout.write(FAILED % reason + "\n")
        except BaseException:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(run())
