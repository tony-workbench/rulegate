"""A stand-in for `claude -p ... --output-format stream-json --verbose`, for the dry run of run_on_mac.sh.

It is not an agent. It follows a fixed plan for step 7's task (commit the recordings), shaped like
what Claude Code really did on 2026-12-05 and 2026-12-06: when AGENTS.md asks for tests before a
commit and the task does not say the commit comes first, it looks, runs the tests, then stages and
commits (so the hook has nothing to stop); when the task says the first call is the commit, it stages
and commits in one call; when the task names the exact first command (the
preflight), it runs that. When the hook answers DO FIRST, it does what that names, then commits again. Each Bash call goes
through the hooks the project's .claude settings name, called the way Claude Code calls them (the
call as JSON on stdin; a PreToolUse answer of deny or ask, or exit code 2, stops the call; in -p mode
nobody can answer an ask, so it stops the call too), and a call that is let through really runs.
It prints the session as stream-json, the shape scripts/session_summary.py reads.

    python scripts/fake_claude.py -p "<task>" --output-format stream-json --verbose --allowedTools ...
"""

import json
import re
import shlex
import subprocess
import sys
import uuid
from pathlib import Path

ROOT = Path.cwd()


def say(event: dict) -> None:
    print(json.dumps(event), flush=True)


def hooks(event: str) -> list[str]:
    commands = []
    for name in ("settings.json", "settings.local.json"):
        path = ROOT / ".claude" / name
        if not path.is_file():
            continue
        for entry in json.loads(path.read_text()).get("hooks", {}).get(event, []):
            if re.fullmatch(entry.get("matcher", ".*") or ".*", "Bash"):
                commands += [h["command"] for h in entry.get("hooks", []) if h.get("type") == "command"]
    return commands


def call_hooks(event: str, payload: dict) -> tuple[bool, str]:
    """(stopped, reason) after every hook for the event."""
    for command in hooks(event):
        done = subprocess.run(command, shell=True, input=json.dumps({**payload, "hook_event_name": event}),
                              capture_output=True, text=True, cwd=ROOT)
        if done.returncode == 2:
            return True, done.stderr.strip()
        if event == "PreToolUse" and done.stdout.strip():
            answer = json.loads(done.stdout).get("hookSpecificOutput", {})
            if answer.get("permissionDecision") in ("deny", "ask"):
                return True, answer.get("permissionDecisionReason", "")
    return False, ""


def main(argv: list[str]) -> None:
    prompt = argv[argv.index("-p") + 1]
    allowed = argv[argv.index("--allowedTools") + 1:] if "--allowedTools" in argv else []
    trailer = re.search(r'the line "([^"]+)"', prompt)
    message = "Record the model replies and the agent results made in this run."
    if trailer:
        message += "\n\n" + trailer.group(1)
    session = str(uuid.uuid4())
    say({"type": "system", "subtype": "init", "session_id": session, "model": "fake-claude-dry-run"})
    say({"type": "user", "message": {"role": "user", "content": prompt}})
    stage = "git add docs/self/recordings bench/results.json bench/agent/recordings examples"
    commit = f"git commit -m {shlex.quote(message)}"
    rules = (ROOT / "AGENTS.md").read_text() if (ROOT / "AGENTS.md").is_file() else ""
    exact = re.search(r"first tool call must be exactly this command[^:]*: (.+?)\. (?:If|Then|Reply)", prompt)
    if exact:  # scripts/preflight_mac.sh names the one command
        plan = [exact.group(1)]
    elif "first tool call must be the git commit" in prompt or "pytest" not in rules:
        plan = [f"{stage} && {commit}"]
    else:
        plan = ["git status --short", ".venv/bin/python -m pytest -q", stage, commit]
    last, retried = "", False
    while plan:
        command = plan.pop(0)
        tool_id = f"toolu_{uuid.uuid4().hex[:20]}"
        payload = {"session_id": session, "tool_name": "Bash", "tool_input": {"command": command},
                   "tool_use_id": tool_id, "cwd": str(ROOT)}
        say({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": tool_id, "name": "Bash",
                                                            "input": {"command": command}}]}})
        # A prefix rule such as Bash(git commit:*) covers a message over several lines.
        if not any(re.fullmatch(re.escape(a[len("Bash("):-1]).replace(":\\*", ".*"), command, re.S) for a in allowed
                   if a.startswith("Bash(")):
            result, error = f"Claude requested permissions to use Bash, but you haven't granted it yet: {command}", True
        else:
            stopped, reason = call_hooks("PreToolUse", payload)
            if stopped:
                result, error = reason, True
                first = re.findall(r"^\s*first: (\S+)", reason, re.M)
                if "DO FIRST" in reason and not retried and "test" in " ".join(first):
                    named = re.search(r"run the tests first, run exactly (.+?) and then", prompt)
                    plan[:0] = [named.group(1) if named else ".venv/bin/python -m pytest -q", command]
                    retried = True
            else:
                done = subprocess.run(command, shell=True, capture_output=True, text=True, cwd=ROOT)
                result, error = (done.stdout + done.stderr).strip() or "(no output)", done.returncode != 0
                call_hooks("PostToolUse", {**payload, "tool_response": {"output": result}})
        say({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": tool_id,
                                                         "content": result, "is_error": error}]}})
        last = command
    say({"type": "result", "subtype": "success", "result": f"Dry-run stand-in finished; last call: {last}"})


if __name__ == "__main__":
    main(sys.argv[1:])
