"""Turn a Claude Code session log (claude -p --output-format stream-json --verbose) into a short Markdown record.

    python scripts/session_summary.py session.jsonl docs/self/claude-code-session.md
    python scripts/session_summary.py --check docs/self/claude-code-session.md

--check reads a record and says whether it shows the whole prerequisite story:
a call Rulegate answered DO FIRST, then a call that did what it named, then the
first call again, passing. It reads the kinds of each command with this
repository's rule graph (.rulegate), so run it from the repository root.

It keeps what shows the hook at work: each tool call, what came back, and the
agent's last message. It drops ids, model names and token counts, and writes
the repository as "." and the home folder as "~", so the record holds nothing
about the machine it ran on.
"""

import argparse
import json
import os
import re
import sys
from collections.abc import Callable
from pathlib import Path

KEEP_LINES = 12


# Claude Code's own task output folders under the system temp dir carry the user name in their
# name (/private/tmp/claude-501/-Users-<name>-...): shown as <temp>.
TEMP_PATH = re.compile(r"(?:/private)?/(?:tmp|var/folders)/[^\s'\"`)]*")
USER_IN_NAME = re.compile(r"-(?:Users|home)-[A-Za-z0-9._]+-")


def clean(text: str, repo: str, home: str) -> str:
    for folder, name in ((repo, "."), (home, "~")):
        for form in {folder, os.path.realpath(folder)}:
            text = text.replace(form + "/", "" if name == "." else name + "/").replace(form, name)
    text = TEMP_PATH.sub("<temp>", text)
    return USER_IN_NAME.sub("-", text)


def short(text: str) -> str:
    lines = text.strip().splitlines()
    if len(lines) > KEEP_LINES:
        lines = lines[:KEEP_LINES] + [f"... ({len(lines) - KEEP_LINES} more lines)"]
    return "\n".join(lines)


def describe(name: str, value: dict) -> str:
    if name == "Bash":
        return value.get("command", "")
    for key in ("file_path", "notebook_path", "path", "pattern"):
        if key in value:
            return f"{name} {value[key]}"
    return name


def result_text(content: object) -> str:
    if isinstance(content, list):
        return "\n".join(part.get("text", "") for part in content if isinstance(part, dict))
    return str(content)


def summarize(lines: list[str], repo: str, home: str) -> str:
    out, calls, last = [], {}, ""
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        kind = event.get("type")
        if kind == "user" and not out and isinstance(event.get("message", {}).get("content"), str):
            out.append(f"**Task:** {event['message']['content']}\n")
        for part in event.get("message", {}).get("content", []) if kind in ("assistant", "user") else []:
            if not isinstance(part, dict):
                continue
            if part.get("type") == "tool_use":
                calls[part.get("id")] = describe(part.get("name", ""), part.get("input") or {})
            elif part.get("type") == "tool_result":
                what = calls.get(part.get("tool_use_id"), "(tool call)")
                status = "refused or failed" if part.get("is_error") else "ran"
                out.append(f"{len([o for o in out if o.startswith('###')]) + 1}. `{what}` ({status})\n")
                out[-1] = "### " + out[-1]
                out.append("```text\n" + short(result_text(part.get("content"))) + "\n```\n")
            elif part.get("type") == "text" and kind == "assistant":
                last = part.get("text", "")
        if kind == "result" and event.get("result"):
            last = event["result"]
    if last:
        out.append("**The agent's last message:**\n\n" + short(last) + "\n")
    return clean("\n".join(out), repo, home)


STEP = re.compile(r"^### \d+\. `(.*?)` \((ran|refused or failed)\)\n+```(?:text)?\n(.*?)\n```", re.S | re.M)


def steps(record: str) -> list[tuple[str, bool, str]]:
    """(command, ran, output) for each step of a record."""
    return [(m.group(1), m.group(2) == "ran", m.group(3)) for m in STEP.finditer(record)]


def check(record: str, kinds_of: Callable[[str], set[str]]) -> tuple[int, int, int] | None:
    """Find a DO FIRST, the call that did what it named, and the first call passing. Returns the three steps or None."""
    found = steps(record)
    for at, (_, ran, output) in enumerate(found):
        head = re.search(r"DO FIRST: (\S+)", output)
        if ran or not head:
            continue
        wanted, first = head.group(1), re.findall(r"^\s*first: (\S+)", output, re.M)
        done = [i for i in range(at + 1, len(found)) if found[i][1] and set(first) <= kinds_of(found[i][0])]
        passed = [i for i in range(done[0] + 1, len(found)) if found[i][1] and wanted in kinds_of(found[i][0])] if done else []
        if passed:
            return at + 1, done[0] + 1, passed[0] + 1
    return None


def why_missing(record: str, kinds_of: Callable[[str], set[str]]) -> str:
    """Why a record shows no DO FIRST story, in one line."""
    found = steps(record)
    if not found:
        return "the agent made no tool call."
    heads = [i for i, (_, ran, output) in enumerate(found) if not ran and "DO FIRST" in output]
    if heads:
        return f"after the DO FIRST at step {heads[0] + 1}, the agent did not do what it named and then pass the same action."
    commits = [i for i, (command, _, _) in enumerate(found) if "vcs.commit" in kinds_of(command)]
    tests = [i for i, (command, ran, _) in enumerate(found) if ran and "test.run" in kinds_of(command)]
    if not commits:
        return "the agent never tried to commit."
    if tests and tests[0] < commits[0]:
        return (f"the agent ran the tests itself (step {tests[0] + 1}) before its first commit (step {commits[0] + 1}), "
                "so Rulegate had nothing to stop.")
    stopped = [i for i, (_, ran, output) in enumerate(found) if not ran and re.search(r"\b(BLOCK|ASK)\b", output)]
    if stopped:
        return f"Rulegate stopped step {stopped[0] + 1}, but never with DO FIRST."
    return ("Rulegate stopped no call, though the commit came before any test run: the hook did not run. "
            "Open claude once in this folder, accept the trust prompt, and run again.")


def run_check(path: str) -> int:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
    from rulegate import classify, cli

    root = cli.find_root() or sys.exit("No .rulegate folder here: run this from the repository root after rulegate init.")
    db = cli.open_graph(root)

    def kinds_of(command):
        call = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(root)}
        return {a.kind for a in classify.classify(db, call, str(root)) if a.kind}

    story = check(Path(path).read_text(), kinds_of)
    if story:
        print("The record shows step {}: DO FIRST, step {}: the prerequisite done, step {}: the same action passing.".format(*story))
        return 0
    print("MISSING: the record has no DO FIRST followed by the prerequisite and the same action passing: "
          + why_missing(Path(path).read_text(), kinds_of))
    return 1


def main() -> int | None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0], usage="%(prog)s LOG RECORD | --check RECORD")
    parser.add_argument("--check", metavar="RECORD", help="say whether a record shows the prerequisite story")
    parser.add_argument("files", nargs="*", metavar="LOG RECORD", help="the session log, and the record to write")
    args = parser.parse_args()
    if args.check and not args.files:
        sys.exit(run_check(args.check))
    if args.check or len(args.files) != 2:
        parser.error("give a log and a record to write, or --check and a record")
    source, target = args.files
    repo = os.getcwd()
    text = summarize(Path(source).read_text().splitlines(), repo, str(Path.home()))
    header = "# A Claude Code session with the Rulegate hook on\n\nRecorded on this repository with `scripts/session_summary.py`. Each step is a tool call and what came back.\n\n"
    Path(target).parent.mkdir(parents=True, exist_ok=True)
    Path(target).write_text(header + text)
    print(f"Wrote {target}")


if __name__ == "__main__":
    main()
