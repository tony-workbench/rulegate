"""Command line: rulegate read | init | check | hook | health | why | log | whatif | learn | mcp | install."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import posixpath
import re
import shlex
import sys
import tempfile
import uuid
from collections import Counter
from collections.abc import Mapping
from pathlib import Path
from typing import Any, TYPE_CHECKING

from .queries import Db

if TYPE_CHECKING:
    from .classify import Action
    from .gate import Verdict
    import relate

try:
    from . import classify, gate, health, install, learn, llm, mcp, meaning, queries, reader, search, store, whatif
except BaseException as error:
    # The hook must answer even when Rulegate cannot load: it asks (see run_hook). Every other command fails as usual.
    if sys.argv[1:2] != ["hook"]:
        raise
    IMPORT_FAILURE = error
else:
    IMPORT_FAILURE = None

ORDER = {"allow": 0, "ask": 1, "do_first": 2, "block": 3}


def find_root(start: Path | str | None = None) -> Path | None:
    """The nearest folder at or above `start` that holds a .rulegate folder."""
    # os.path, not Path.resolve() and is_dir(): those raise for a name the system cannot hold, and the hook reads
    # every word of a command as a path (a commit message of 300 characters, a base64 string).
    path = os.path.abspath(start or os.getcwd())
    if len(path) > 4096:
        path = path[:4096].rpartition("/")[0]  # nothing below this can be on disk
    here = Path(os.path.realpath(path))
    for folder in [here, *here.parents]:
        if os.path.isdir(folder / ".rulegate"):
            return folder
    return None


def open_graph(root: Path) -> relate.Connection:
    return store.connect(os.environ.get("RULEGATE_DB") or str(Path(root) / ".rulegate" / "graph"))


def decide(db: Db, call: dict, root: Path | str, session: str, write: bool = True) -> tuple[str, list[Verdict]]:
    """Check every action in one tool call. Returns (worst decision, verdicts).

    Actions are checked in order and each is added to the history, as pending, before
    the next is checked. An earlier action counts as done for a later one in the same
    call only when the later one runs just if it worked ("review && push"; not
    "review; push" or "review || true; push"). Once the call has run, `finished` marks
    what it did as done if it worked (the hook does this on PostToolUse). If the call as
    a whole is not allowed, none of it runs, so its actions are marked as held.
    """
    verdicts = []
    call_id = (call or {}).get("tool_use_id") or uuid.uuid4().hex
    if not db.execute(queries.get("rule_count")).single()["n"]:
        # An empty store is a setup mistake, not a rule set that allows everything.
        text = json.dumps((call or {}).get("tool_input") or {})[:200]
        action = classify.Action("", "", unknown="no rules are loaded; run: rulegate init --rules <file>", text=text)
        verdict = gate.check(db, action, session)
        return verdict.decision, [verdict]
    actions = classify.classify(db, call, str(root))
    # An ask kept for when the rest of the call is allowed (Action.fallback: a folder Rulegate cannot work out).
    fallback = [a for a in actions if getattr(a, "fallback", False)]
    try:
        for step, action in enumerate(a for a in actions if not getattr(a, "fallback", False)):
            verdict = gate.check(db, action, session, call=call_id, assured=action.after)
            # Recorded even for a preview, so "backup && delete" counts the backup as the hook would;
            # a preview takes its actions out again below, so nothing that never ran stays in the history.
            gate.record(db, action, verdict, session, call_id, step)
            verdicts.append(verdict)
        if fallback and all(v.decision == "allow" for v in verdicts):
            for action in fallback:
                verdict = gate.check(db, action, session, call=call_id, assured=action.after)
                gate.record(db, action, verdict, session, call_id, len(verdicts))
                verdicts.append(verdict)
    finally:
        if not write:
            gate.forget(db, session, call_id)
    hint = leave_out_command([v for v in verdicts if v.decision != "allow"])
    if hint:
        first = next(v for v in verdicts if v.decision != "allow" and getattr(v.action, "leave_out", ""))
        first.notes.append(hint)
    guard = self_change(call, actions, root)
    if guard:
        # The agent being checked may not rewrite what checks it, whatever the rules say.
        verdicts.append(gate.Verdict("ask", classify.Action("rulegate.change", guard[1], text=guard[0]), notes=[guard[0]]))
    worst = max((v.decision for v in verdicts), key=ORDER.get, default="allow")
    if write and worst != "allow":
        gate.hold(db, session, call_id)
    return worst, verdicts


# How a formatter or fixer run over a folder is told to leave paths out: (leading words, its option, how the paths
# are given: one regular expression, a comma-separated list, a list of globs, prettier's !negated patterns).
LEAVE_OUT = [
    (["black"], "--extend-exclude", "regex"),
    (["ruff", "format"], "--extend-exclude", "comma"),
    (["ruff", "check"], "--extend-exclude", "comma"),
    (["isort"], "--skip-glob", "glob"),
    (["autopep8"], "--exclude", "comma-glob"),
    (["yapf"], "--exclude", "glob"),
    (["eslint"], "--ignore-pattern", "glob"),
    (["prettier"], "", "negated"),
    (["biome"], "", "none"),
]


def leave_out_command(verdicts: list[Verdict]) -> str:
    """For a formatter run over a folder (`black .`) that would reach files a rule keeps: the same command with
    those files' folders left out, ready to run (`black . --extend-exclude 'src/api/generated'`), as a note.
    "" when no such tool, or the tool has no option for it."""
    found = [v.action for v in verdicts if getattr(v.action, "leave_out", "") and getattr(v.action, "formatter", None)]
    if not found:
        return ""
    tokens = found[0].formatter
    paths = list(dict.fromkeys(a.leave_out.rstrip("/") for a in found if a.formatter == tokens))
    for lead, option, style in LEAVE_OUT:
        if not classify.argv_matches(tokens, lead):
            continue
        folders = paths
        if style == "regex":
            extra = [option, "|".join(re.escape(p) for p in folders)]
        elif style == "comma":
            extra = [option, ",".join(folders)]
        elif style == "comma-glob":
            extra = [option, ",".join(p + "/*" if not os.path.splitext(p)[1] else p for p in folders)]
        elif style == "glob":
            extra = [w for p in folders for w in (option, p + "/**" if not os.path.splitext(p)[1] else p)]
        elif style == "negated":
            extra = ["!" + (p + "/**" if not os.path.splitext(p)[1] else p) for p in folders]
        else:
            return ""
        command = shlex.join(list(tokens) + extra)
        return f"to run it without touching {', '.join(paths)}: `{command}`"
    return ""


def simulate(db: Db, call: dict, root: Path | str, session: str, ok: bool = True) -> tuple[str, list[Verdict]]:
    """`decide`, then, if the call is allowed, let it run and end as `ok` says, as the hook would see it.

    For benches, tests and the demo page, where no tool runs: an allowed call is taken to run and
    (unless `ok` is False) to work, so what it surely did counts as done for later calls.
    """
    call = dict(call or {})
    call.setdefault("tool_use_id", uuid.uuid4().hex)
    worst, verdicts = decide(db, call, root, session)
    if worst == "allow":
        gate.finished(db, session, call["tool_use_id"], ok)
    return worst, verdicts


# What Rulegate itself runs on: its store and the agent settings that call the hook.
PROTECTED = (".rulegate", ".claude/settings.json", ".claude/settings.local.json", ".mcp.json")
# Settings in the home folder can turn every hook off, so they are Rulegate's setup too.
HOME_PROTECTED = (".claude/settings.json", ".claude/settings.local.json")
CHANGING_COMMANDS = {"init", "learn", "install", "read"}


def self_change(call: dict, actions: list[Action], root: Path | str | None = None) -> tuple[str, str] | None:
    """(reason, target) when a call would change Rulegate's own rules or hook, else None.

    Paths in the call are read from the call's folder; action targets are relative to the repo root.
    """
    cwd = (call or {}).get("cwd") or (str(root) if root else "")
    root = str(root or cwd)
    real_root = os.path.realpath(root) if root else ""

    def in_repo(path, base):
        """The path relative to the repo root, read in a few ways (as given, and with links resolved)."""
        if not os.path.isabs(path):
            if not base:
                return {posixpath.normpath(path)}
            path = os.path.join(base, path)
        if not root:
            return set()
        found = {os.path.relpath(os.path.normpath(path), root),
                 os.path.relpath(os.path.normpath(os.path.join(os.path.realpath(os.path.dirname(path)),
                                                               os.path.basename(path))), real_root),
                 os.path.relpath(os.path.realpath(path), real_root)}
        return {posixpath.normpath(p.replace("\\", "/")) for p in found}

    def protected(path, base=None):
        path = os.path.expandvars(os.path.expanduser((path or "").replace("\\", "/")))
        if os.path.isabs(path):
            home = os.path.expanduser("~")
            if any(os.path.normpath(path) == os.path.join(home, p) for p in HOME_PROTECTED):
                return True
        for rel in in_repo(path, root if base is None else base):
            if rel in (".", "", "..") or rel.startswith("../"):
                continue
            # The protected file itself, anything inside it, or a folder that holds it (.claude holds the hook settings).
            if any(rel == p or rel.startswith(p + "/") or p.startswith(rel + "/") for p in PROTECTED):
                return True
        return False

    def changes(target):
        return f"this changes Rulegate's own setup ({target}); the owner decides", target

    plugins = os.path.join(os.path.expanduser("~"), ".claude", "plugins")

    def in_plugins(path, base):
        """A path in Claude Code's plugin folder, where the Rulegate plugin and its hook live."""
        path = os.path.expandvars(os.path.expanduser((path or "").replace("\\", "/")))
        if not os.path.isabs(path):
            path = os.path.join(base or root, path)
        full = os.path.normpath(path)
        return full == plugins or full.startswith(plugins + os.sep) or plugins.startswith(full + os.sep)

    for action in actions:
        if action.kind and not action.kind.endswith(".read") and (protected(action.target)
                                                                   or in_plugins(action.target, root)):
            return changes(action.target)
    tool = (call or {}).get("tool_name")
    tool_input = (call or {}).get("tool_input")
    if not isinstance(tool_input, dict):
        return None
    if tool in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
        path = tool_input.get("file_path") or tool_input.get("notebook_path") or ""
        if protected(path, cwd) or in_plugins(path, cwd):
            return changes(path)
    if tool == "Bash":
        command = str(tool_input.get("command") or "")
        if turned_off := turns_off_rulegate(command):
            return turned_off
        words = [w.strip("'\"") for w in re.split(r"[\s;&|()`]+|\$\(", command) if w.strip("'\"")]
        for n, word in enumerate(words):
            # rulegate init, .venv/bin/rulegate init, $(which rulegate) init, python -m rulegate.cli init
            program = os.path.basename(word) == "rulegate" or (
                n and words[n - 1] == "-m" and word.split(".")[0] == "rulegate")
            after = words[n + 1] if n + 1 < len(words) else ""
            if program and after in CHANGING_COMMANDS:
                return f"rulegate {after} changes the rules Rulegate checks against; the owner decides", ".rulegate"
        # Code given to an interpreter on the command line can call Rulegate too (python -c "...cli.main(['init'])").
        code = re.findall(r"[A-Za-z_][\w.]*", command)
        if re.search(r"\s-[ce]\s", f" {command} ") and any(w.split(".")[0] == "rulegate" for w in code) \
                and CHANGING_COMMANDS & set(code):
            return "code on the command line runs a Rulegate command that changes its rules; the owner decides", ".rulegate"
        # Any other program that names Rulegate's setup (relate -d .rulegate/graph "... DELETE ...") may change it,
        # unless the call is known to only read it.
        read = {posixpath.normpath(a.target) for a in actions if a.kind and a.kind.endswith(".read")}
        # Each place Relate opens the store without writing to it may name it once; a second mention is asked about.
        opened_read_only = Counter(relate_read_only_stores(command))
        for word in words:
            if opened_read_only[word]:
                opened_read_only[word] -= 1
                continue
            if protected(word, cwd) and not in_repo(word, cwd) & read:
                return changes(word)
    return None


def turns_off_rulegate(command: str) -> tuple[str, str] | None:
    """(reason, target) when a shell command turns the Rulegate hook off from outside its files: Claude
    Code's plugin commands (claude plugin disable|uninstall rulegate, claude plugin marketplace remove),
    its settings for hooks (claude config set disableAllHooks), or removing the rulegate package."""
    try:
        commands = list(classify.split_commands(classify.substitute_known(command)))
    except ValueError:
        commands = []
    for tokens, _ in commands:
        words = [w for w in classify.strip_wrappers(list(tokens)) if w]
        while words and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", words[0]):
            words = words[1:]
        if not words:
            continue
        program = os.path.basename(words[0])
        rest = [w for w in words[1:] if not w.startswith("-")]
        lowered = " ".join(words).lower()
        if program in ("claude", "claude-code") and rest[:1] in (["plugin"], ["plugins"]):
            step = rest[1:3]
            if step[:1] and step[0] in ("disable", "uninstall", "remove", "rm") and (
                    "rulegate" in lowered or len(rest) < 3):
                return ("this turns off the Rulegate plugin, which checks every tool call; the owner decides",
                        "claude plugin")
            if step[:1] == ["marketplace"] and step[1:2] and step[1] in ("remove", "rm"):
                return ("this removes a plugin marketplace, which may hold the Rulegate plugin; the owner decides",
                        "claude plugin marketplace")
        if program in ("claude", "claude-code") and rest[:1] == ["config"] and (
                "hook" in lowered or "disableallhooks" in lowered):
            return "this changes Claude Code's hook settings, which run Rulegate; the owner decides", "claude config"
        if program in ("pip", "pip3", "pipx", "uv", "python", "python3") and "uninstall" in rest and "rulegate" in lowered:
            return "this removes Rulegate, which checks every tool call; the owner decides", "rulegate"
        if program in ("uv", "pipx") and rest[:2] in (["tool", "uninstall"], ["remove"]) and "rulegate" in lowered:
            return "this removes Rulegate, which checks every tool call; the owner decides", "rulegate"
    return None


# Relate's options that take a value, and the ones that make a read-only open write after all.
RELATE_VALUE_OPTIONS = {"-d", "--database", "--wal-dir", "--param", "--fetch-params", "--mode", "--format", "--namespace",
                        "--snapshot-format", "--load", "--preview", "--width", "--max-rows", "--timeout",
                        "--to-snapshot-format", "--markdown-body-properties", "--durability-mode",
                        "--checkpoint-interval-secs", "--load-csv-dir", "--logical-graph-size-limit",
                        "--expression-memory-limit", "--concurrent-logical-workspace-limit", "--max-traversal-depth"}
RELATE_WRITES_ANYWAY = {"--load"}


def relate_read_only_stores(command: str) -> list[str]:
    """The words in a command that name a store Relate only reads.

    `relate -d STORE --read-only ...` (or `relate query ...`) opens it without writing, `relate info -d STORE`
    prints its metadata, and `relate clone STORE DEST` copies it (STORE is only read). Every other use,
    and DEST, is left out.
    """
    try:
        commands = list(classify.split_commands(classify.substitute_known(command)))
    except ValueError:
        return []
    found = []
    for tokens, _ in commands:
        tokens = classify.strip_wrappers(list(tokens)) if tokens else []
        if not tokens or os.path.basename(tokens[0]) != "relate":
            continue
        rest = tokens[1:]
        sub = rest[0] if rest and rest[0] in ("query", "info", "clone") else None
        if rest and sub is None and not rest[0].startswith("-") and rest[0] in {
                "pull", "import", "push", "skill", "upgrade", "update", "telemetry", "agent-feedback", "run", "serve",
                "agent-context", "extension"}:
            continue
        if sub:
            rest = rest[1:]
        values, positional, flags = [], [], set()
        at = 0
        while at < len(rest):
            word = rest[at]
            name = word.split("=", 1)[0]
            if word.startswith("-") and name in RELATE_VALUE_OPTIONS:
                flags.add(name)
                if "=" in word:
                    values.append((name, word.split("=", 1)[1], word))
                elif at + 1 < len(rest):
                    values.append((name, rest[at + 1], rest[at + 1]))
                    at += 1
            elif word.startswith("-"):
                flags.add(name)
            else:
                positional.append(word)
            at += 1
        if flags & RELATE_WRITES_ANYWAY:
            continue
        if sub == "clone":
            found += positional[:1] + [shown for name, _, shown in values if name == "--wal-dir"]
        elif sub == "info" or "--read-only" in flags:
            found += [shown for name, _, shown in values if name in ("-d", "--database")]
    return found


def cmd_init(args: argparse.Namespace) -> None:
    root = Path(args.dir).resolve()
    (root / ".rulegate").mkdir(parents=True, exist_ok=True)
    # The graph and the session history are this machine's own: git leaves the whole folder out.
    (root / ".rulegate" / ".gitignore").write_text("*\n")
    db = open_graph(root)
    removed = store.load_file(db, args.rules, replace=True)
    search.prepare(db, fetch=True)
    count = db.execute(queries.get("rule_count")).single()["n"]
    print(f"Loaded {count} rules into {root / '.rulegate' / 'graph'}")
    if removed:
        print(f"Removed {len(removed)} rule(s) the file no longer has: {', '.join(removed)}")
    if not count:
        print("With no rules, every tool call will be asked about.", file=sys.stderr)
    if meaning.problem:
        print(f"Plain-word search runs without the local text model: {meaning.problem}.", file=sys.stderr)


# Where one action described in words ends and the next begins.
NEXT_STEP = re.compile(r"\s*(?:;|,?\s+and then\s+|,?\s+then\s+|,\s+and\s+|\s+and\s+)\s*", re.I)


def describe(db: Db, root: Path, text: str, session: str) -> list[tuple[str, list, Verdict]]:
    """Decide actions given in plain words: find each one's kind and files by search, then decide it as usual."""
    verdicts = []
    for part in [p for p in NEXT_STEP.split(text) if p.strip()]:
        kinds, action, in_words = search.read_step(db, root, part)
        # Words that name no files may or may not reach a rule for one folder inside the repo:
        # the gate asks about it, a missing first step still comes first, and a firm block is
        # left to words or a command that name the files.
        verdicts.append((part, kinds, gate.check(db, action, session, in_words=in_words)))
    return verdicts


class Traced:
    """A store that writes down every statement it runs: its file, parameters, rows and time (check --show-cypher)."""

    def __init__(self, db: Db) -> None:
        self.db, self.runs = db, []

    def execute(self, statement: str, params: dict | None = None) -> Rows:
        import time
        began = time.perf_counter()
        rows = Rows(self.db.execute(statement, params) if params is not None else self.db.execute(statement))
        self.runs.append({"name": queries.name_of(statement), "params": params or {}, "rows": len(rows),
                          "ms": (time.perf_counter() - began) * 1000})
        return rows

    def __getattr__(self, name):
        return getattr(self.db, name)

    def report(self) -> str:
        total = sum(r["ms"] for r in self.runs)
        lines = [f"Relate ran {len(self.runs)} statements in {total:.1f} ms (src/rulegate/queries/<name>.cypher):"]
        width = max([len(r["name"]) for r in self.runs] + [0])
        for r in self.runs:
            params = " ".join(f"${k}={json.dumps(v, default=str)}" for k, v in r["params"].items()
                              if v not in (None, "", [], False))
            params = params if len(params) <= 90 else params[:87] + "..."
            lines.append(f"  {r['name']:<{width}}  {r['rows']:>3} row{'s' if r['rows'] != 1 else ' '}  {r['ms']:6.2f} ms  {params}")
        return "\n".join(lines)


class Rows(list):
    """Query rows kept as a list, with the `.single()` and `.fetchall()` the Relate cursor offers."""

    def single(self) -> Mapping[str, Any] | None:
        return self[0] if self else None

    def fetchall(self) -> list:
        return list(self)


def cmd_check(args: argparse.Namespace) -> None:
    root = find_root() or sys.exit("No .rulegate folder here. Run: rulegate init --rules <file>")
    db = open_graph(root)
    if args.show_cypher:
        db = Traced(db)
    if args.describe:
        worst = "allow"
        for part, kinds, verdict in describe(db, root, args.command, args.session):
            print(f"{part!r} reads as {kinds[0] if kinds else 'no known action'}"
                  + (f" (or: {', '.join(kinds[1:])})" if kinds[1:] else ""))
            print(verdict.explain())
            worst = max(worst, verdict.decision, key=ORDER.get)
        sys.exit(0 if worst == "allow" else 2)
    call = {"tool_name": "Bash", "tool_input": {"command": args.command}, "cwd": os.getcwd()}
    if args.tool:
        call = {"tool_name": args.tool, "tool_input": {"file_path": args.command}, "cwd": os.getcwd()}
    # `check` only answers: what it records while deciding is taken out again, so a check cannot
    # record work that never ran.
    worst, verdicts = decide(db, call, root, args.session, write=False)
    if not verdicts:
        print("ALLOW: no rule covers this.")
    for verdict in sorted(verdicts, key=lambda v: -ORDER[v.decision]):  # the deciding answer first
        print(verdict.explain())
    if args.show_cypher:
        print(db.report())
    sys.exit(0 if worst == "allow" else 2)


# Absolute paths named anywhere in a tool call (a file path, or a word in a command).
ABSOLUTE_PATH = re.compile(r"""(?:^|[\s'"=:(,])((?:/|~/)[^\s'";|&()<>`,]*)""")
# Words in a command or path: what is left between spaces, quotes and the shell's operators.
WORD = re.compile(r"""[^\s'";|&()<>`]+""")
HOME_VARIABLE = re.compile(r"\$(?:HOME\b|\{HOME\})")
# Tool input fields that hold a command or a path, read for relative paths too.
PATH_FIELDS = ("command", "file_path", "notebook_path", "path")
# Every tool the hook is set up for; each one names its files.
HOOK_TOOLS = ("Bash", "Read", "Write", "Edit", "MultiEdit", "NotebookEdit", "Grep", "Glob")


def _paths_only():
    """The classifier with one kind that every command and tool performs on every path it names.

    It is used before any rule set is chosen, so it knows no vocabulary: it only follows the shell
    (cd, variables, $HOME, git -C, find, xargs) to the full path of each thing a call names.
    """
    kind = {"id": "path", "tools": list(HOOK_TOOLS), "commands": "[]", "target": "args", "description": ""}

    class Store:
        def execute(self, statement, params=None):
            return [kind] if statement == queries.get("kinds") else []

    class PathsOnly(classify.Classifier):
        def match(self, tokens):
            if tokens and ("/" in tokens[0] or tokens[0].endswith((".sh", ".py"))):
                return []  # a script file: read it as the classifier does
            return [({**kind, "commands": []}, 1, {"targets": "all"})]

        def resource_kinds(self, target, folder):
            return [], []

    return PathsOnly(Store(), "/")


def named_paths(call: dict) -> list[str]:
    """Full paths a call names or reaches: the classifier's targets, then each word read as a path."""
    cwd = call.get("cwd") or os.getcwd()
    found = []
    for action in _paths_only().tool(call):
        if action.target and os.path.isabs(action.target):
            found.append(action.target)
    home = os.path.expanduser("~")
    tool_input = call.get("tool_input")
    for key, value in tool_input.items() if isinstance(tool_input, dict) else []:
        if not isinstance(value, str):
            continue
        found += [os.path.expanduser(p) for p in ABSOLUTE_PATH.findall(value)]
        if key not in PATH_FIELDS:
            continue
        for word in WORD.findall(value):
            word = HOME_VARIABLE.sub(lambda _: home, word.split("=")[-1])
            if word in (".", "..", "~") or "/" in word:
                found.append(os.path.normpath(os.path.join(cwd, os.path.expanduser(word))))
    return found


def hook_roots(call: dict) -> list[Path]:
    """The rule sets that decide a hook call; the strictest of their answers wins.

    The one at or above the call's folder (else the one at or above the project folder Claude Code
    names in CLAUDE_PROJECT_DIR), and the one at or above every path the call reaches, however it is
    written (absolute, relative, after a cd, through $HOME), so a call made in one repository cannot
    step around another repository's rules. A call that reaches no rule set gets none, and the hook
    says nothing.
    """
    roots = []
    root = find_root(call.get("cwd") or None)
    project = os.environ.get("CLAUDE_PROJECT_DIR")
    if not root and project:
        root = find_root(project)
    if root:
        roots.append(root)
    for path in named_paths(call):
        found = find_root(path)
        if found and found not in roots:
            roots.append(found)
    return roots


# Seconds the hook may take. Claude Code lets a call through when a hook runs out of its own time
# (install.HOOK_TIMEOUT and hooks/hooks.json), so the hook stops first and asks.
HOOK_BUDGET = 20


def hook_budget() -> float:
    """HOOK_BUDGET, or less when RULEGATE_HOOK_BUDGET asks for less (never more)."""
    try:
        value = float(os.environ.get("RULEGATE_HOOK_BUDGET", ""))
    except ValueError:
        return HOOK_BUDGET
    return value if 0 < value < HOOK_BUDGET else HOOK_BUDGET


# The events after a call ran: it worked (PostToolUse) or it failed (PostToolUseFailure).
AFTER = ("PostToolUse", "PostToolUseFailure")


def succeeded(call: dict) -> bool:
    """True when the hook input after a call says the call ran to the end and worked.

    PostToolUseFailure means it failed. After PostToolUse, a response that is the error text, says it
    was interrupted, carries a non-zero exit code or an error flag, or says the command still runs in
    the background (so it has not finished) does not count as worked.
    """
    if call.get("hook_event_name") != "PostToolUse":
        return False
    tool_input = call.get("tool_input") if isinstance(call.get("tool_input"), dict) else {}
    if tool_input.get("run_in_background"):
        return False
    response = call.get("tool_response")
    if response is None:
        return True
    if not isinstance(response, dict):
        return False
    if response.get("interrupted") or response.get("is_error") or response.get("isError") or response.get("success") is False:
        return False
    if response.get("backgroundTaskId") or response.get("background_task_id"):
        return False
    for key in ("exit_code", "exitCode", "returnCode", "return_code", "code"):
        if isinstance(response.get(key), int) and not isinstance(response.get(key), bool) and response[key] != 0:
            return False
    return True


# What a test runner or a review script prints when the run worked, and what it prints when anything failed or
# errored. A summary that says it worked and nothing that says it failed is read as a run that worked. A review
# script's own pass line counts: "reviewed" (the examples' scripts/review.sh), "review passed", "review ok",
# ruff's "All checks passed!" and mypy's "Success: no issues found".
PASSED = re.compile(r"(?m)\b\d+ passed\b|^OK(?: \(|$)|^ok\s+\S+\s|test result: ok\.|^Tests:.*\b\d+ passed|"
                    r"^\s*Tests\s+\d+ passed|^PASS\b|^\s*reviewed\.?\s*$|^\s*review (?:passed|ok)\b|"
                    r"^All checks passed!?\s*$|^Success: no issues found")
FAILED = re.compile(r"(?mi)\b[1-9]\d* (?:failed|errors?)\b|^(?:FAILED|ERROR|FAIL)\b|test result: FAILED|"
                    r"\bInterrupted\b|no tests ran|collected 0 items|\b\d+ failing\b|\breview failed\b|"
                    r"^Found \d+ errors?\b")


def output_shows_success(call: dict) -> bool:
    """True when a shell call's output (stdout and stderr) shows a test run or review that worked: pytest's "12
    passed" with nothing failed or errored, unittest's OK, cargo's "test result: ok.", go's "ok", jest's "Tests: N
    passed", a review script's "reviewed" (PASSED). Used for a run whose exit code output-only commands after it
    hid (`pytest -q | tail -3`, `bash scripts/review.sh | head -20`)."""
    if call.get("tool_name") != "Bash":
        return False
    response = call.get("tool_response")
    if not isinstance(response, dict):
        return False
    text = "\n".join(str(response.get(key) or "") for key in ("stdout", "stderr", "output"))
    return bool(PASSED.search(text)) and not FAILED.search(text)


def ask_answer(reason: str) -> None:
    """The hook's answer when it cannot decide: ask the owner."""
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse", "permissionDecision": "ask", "permissionDecisionReason": reason}}))


def cmd_hook(args: argparse.Namespace | None) -> None:
    """Claude Code PreToolUse hook (and PostToolUse / PostToolUseFailure, to note a call ran and whether
    it worked). Reads the call on stdin.

    It only ever denies or asks. It never approves a call, so it cannot widen
    what the agent is allowed to do. If Rulegate itself fails, in any way, it asks.
    If deciding takes longer than its time budget, a watchdog asks and ends the
    process, so Claude Code gets an answer before its own timeout lets the call run.
    """
    import threading

    state = {"event": None}
    finished = threading.Event()
    answering = threading.Lock()
    budget = hook_budget()

    def watchdog():
        if finished.wait(budget):
            return
        with answering:
            if finished.is_set():
                return
            try:
                if state["event"] not in AFTER:
                    ask_answer(f"Rulegate could not check this call within {budget:g} seconds, so it asks.")
                sys.stdout.flush()
            finally:
                os._exit(0)  # the check is still running in the main thread; the answer is given

    # Deciding stays on this thread: a Relate connection may only be used on the thread that opened it.
    threading.Thread(target=watchdog, daemon=True).start()
    try:
        worst, reason = hook_answer(state)
    except BaseException as error:  # a failure of any kind must not let the call through unchecked
        worst, reason = "ask", f"Rulegate could not check this call: {type(error).__name__}: {error}"
        if state["event"] in AFTER:
            worst = "allow"  # the call has already run; there is nothing to stop
    with answering:
        finished.set()
        if worst == "allow":
            return
        print(json.dumps({
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "ask" if worst == "ask" else "deny",
                "permissionDecisionReason": reason,
            }
        }))


def seen_file(session: str) -> Path:
    """Where the hook keeps the rule sets a session has been checked against (outside every repository)."""
    name = hashlib.sha256(str(session).encode()).hexdigest()[:24]
    return Path(tempfile.gettempdir()) / "rulegate-seen" / name


def remember_stores(session: str, roots: list[Path]) -> None:
    path = seen_file(session)
    try:
        known = set(path.read_text().splitlines()) if path.is_file() else set()
        new = [str(r) for r in roots if str(r) not in known]
        if new:
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a") as handle:
                handle.write("".join(f"{r}\n" for r in new))
    except OSError:
        pass


def missing_store(call: dict, session: str) -> str | None:
    """A reason to ask when a call reaches no rule set but one should be there: this session was checked
    against a rule set at or above the call's folder that is now gone. Something removed the checks
    (git stash --all, git clean -x, rm); the owner decides. A repository that never had a store in this
    session is left alone, even when its .gitignore lists .rulegate: a fresh clone of a project that
    uses Rulegate has none until someone runs init. None otherwise."""
    folders = [call.get("cwd") or os.getcwd()]
    if os.environ.get("CLAUDE_PROJECT_DIR"):
        folders.append(os.environ["CLAUDE_PROJECT_DIR"])
    try:
        seen = seen_file(session).read_text().splitlines() if seen_file(session).is_file() else []
    except OSError:
        seen = []
    for folder in folders:
        try:
            here = Path(folder).expanduser().resolve()
        except OSError:
            continue
        for root in seen:
            root = Path(root)
            if (here == root or root in here.parents) and not (root / ".rulegate").is_dir():
                return (f"Rulegate checked this session against the rules in {root}/.rulegate, and they are gone. "
                        "Something removed them (git stash --all, git clean -x, rm); the owner decides. "
                        "Put them back (git stash pop) or run: rulegate init --rules <file>")
    return None


def started_file(session: str, call_id: str) -> Path:
    """Where the hook notes when a shell call was checked, so what it changed can be found once it ran."""
    name = hashlib.sha256(f"{session}\0{call_id}".encode()).hexdigest()[:24]
    return Path(tempfile.gettempdir()) / "rulegate-calls" / name


CALL_WRITES = """
MATCH (:Session {id: $session})-[:DID]->(a:Action {call: $call})-[:IS]->(:ActionKind {id: $kind})
RETURN DISTINCT a.target AS target
"""
SET_LEAVES = """
MATCH (:Session {id: $session})-[:DID]->(a:Action {call: $call})-[:IS]->(:ActionKind {id: $kind})
WHERE a.target = $target
SET a.leaves = $leaves
"""
CHANGED_LIMIT = 200  # files one shell call is read as having changed, at most
LISTING_LIMIT = 2000  # untracked and ignored paths kept in a call's note, at most


def _git_status(root, *options):
    """git status --porcelain -z with the options: [(status, path)], or None when git cannot say."""
    import subprocess
    try:
        out = subprocess.run(["git", "-C", str(root), "status", "--porcelain", "-z", *options],
                             capture_output=True, timeout=5, env=dict(os.environ, GIT_OPTIONAL_LOCKS="0"))
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    fields = out.stdout.decode("utf-8", "surrogateescape").split("\0")
    found, at = [], 0
    while at < len(fields):
        entry = fields[at]
        at += 1
        if len(entry) < 4:
            continue
        status, path = entry[:2], entry[3:]
        if "R" in status or "C" in status:
            at += 1  # the name it had before
        found.append((status, path))
    return found


def untracked_listing(root: Path) -> list[str]:
    """What is in the repository that git does not track, as git lists it (a folder whose files are all
    untracked or ignored once, as "dir/"), with every folder at the top: the note a shell call's check keeps,
    so the files and folders the call makes can be told apart from those that were there (new_paths)."""
    found = set()
    for status, path in _git_status(root, "--ignored", "--untracked-files=normal") or []:
        if status in ("??", "!!") and not path.startswith(".rulegate"):
            found.add(path)
            if len(found) >= LISTING_LIMIT:
                break
    try:
        for entry in os.scandir(str(root)):
            if entry.is_dir(follow_symlinks=False) and entry.name not in (".git", ".rulegate"):
                found.add(entry.name + "/")
    except OSError:
        pass
    return sorted(found)


def new_paths(root: Path, before: list[str] | None, started: float) -> list[str]:
    """Folders and files the call made: listed by untracked_listing now and not before, and made (or, for a
    file renamed into place, renamed) at or after `started`. Paths from the root; folders end with "/"."""
    if before is None:
        return []
    old = set(before)
    made = []
    for path in untracked_listing(root):
        if path in old or any(path.startswith(p) for p in old if p.endswith("/")):
            continue
        try:
            info = os.lstat(os.path.join(str(root), path))
        except OSError:
            continue
        born = getattr(info, "st_birthtime", None)
        if (born if born is not None and path.endswith("/") else info.st_ctime) >= started:
            made.append(path)
            if len(made) >= CHANGED_LIMIT:
                break
    return made


def changed_since(root: Path, started: float, before: list[str] | None = None) -> list[tuple[str, bool]]:
    """Files in the repository at `root` that git lists as changed or new and that were written at or after
    `started`: [(path from the root, whether the file is new since then)]. [] outside a git repository.

    `before` is the untracked_listing taken when the call was checked: a file it does not list that is there
    now is new, even when the file itself is older (sed -i.bak renames the original to x.bak)."""
    found = []
    made = set(new_paths(root, before, started))
    for status, path in _git_status(root, "--untracked-files=all") or []:
        if path.startswith(".rulegate/") or path.endswith("/"):
            continue
        try:
            info = os.lstat(os.path.join(str(root), path))
        except OSError:
            continue
        listed_new = path in made or any(path.startswith(m) for m in made if m.endswith("/"))
        if info.st_mtime >= started or (listed_new and info.st_ctime >= started):
            born = getattr(info, "st_birthtime", None)
            found.append((path, status == "??" and (listed_new or (born is not None and born >= started))))
            if len(found) >= CHANGED_LIMIT:
                break
    # Ignored files and new folders: git status above leaves them out, the listings do not.
    for path in sorted(made):
        if not any(path == p for p, _ in found) and len(found) < CHANGED_LIMIT:
            found.append((path, True))
    return found


def note_changes(db: Db, root: Path, session: str, call: str, command: str, started: float,
                 before: list[str] | None = None) -> None:
    """After a shell call ran: each file in the repository it changed counts as written by the session. A file
    the call's own check already read as written gets a hash of what it holds now, so undoing it later is known
    to undo only the session's work; any other file it changed (a project script's output) is added as a write,
    so a backup or review made before it is stale."""
    kind = next((r["id"] for r in db.execute(queries.get("kinds")) if "Write" in (r["tools"] or [])), None)
    if not kind:
        return
    changed = changed_since(root, started, before)
    if not changed:
        return
    known = {r["target"] for r in db.execute(CALL_WRITES, {"session": session, "call": call, "kind": kind})}
    resources = [(r["id"], r["globs"] or []) for r in db.execute(queries.get("resources"))]
    for step, (path, new) in enumerate(changed):
        folder = path.endswith("/")
        path = path.rstrip("/")
        try:
            with open(os.path.join(str(root), path), "rb") as handle:
                leaves = hashlib.sha256(handle.read()).hexdigest()
        except OSError:
            leaves = None
        target = gate.redact(path)
        if folder and target in known:
            continue
        if target in known:
            db.execute(SET_LEAVES, {"session": session, "call": call, "kind": kind, "target": target, "leaves": leaves})
            continue
        action = classify.Action(kind, path, exists=not new, text=f"{command} (changed {path})", leaves=leaves,
                                 scratch=classify.scratch_path(path, classify.matching(path, resources)))
        verdict = gate.Verdict("allow", action, gate.scope_of(db, path))
        gate.record(db, action, verdict, session, call, 10000 + step)


def hook_answer(state: dict) -> tuple[str, str]:
    """(worst decision, reason) for the call on stdin; ("allow", "") when the hook has nothing to say."""
    call = json.load(sys.stdin)
    if not isinstance(call, dict):
        raise ValueError("the call is not a JSON object")
    event = state["event"] = call.get("hook_event_name")
    roots = hook_roots(call)
    session = call.get("session_id") or "default"
    if not roots:
        gone = None if event in AFTER else missing_store(call, session)
        return ("ask", gone) if gone else ("allow", "")
    if event not in AFTER:
        remember_stores(session, roots)
    started, listings = None, {}
    if event in AFTER and call.get("tool_name") == "Bash" and call.get("tool_use_id"):
        note = started_file(session, call["tool_use_id"])
        try:
            saved = json.loads(note.read_text())
            note.unlink()
            started = float(saved["started"])
            listings = saved.get("listings") or {}
        except (OSError, ValueError, TypeError, KeyError):
            pass
    if event in AFTER:
        # The call ran (if the hook asked about it, the owner approved it). Only now does what it
        # did count as done, and only if it worked.
        if call.get("tool_use_id"):
            ok = succeeded(call)
            for root in roots:
                db = open_graph(root)
                try:
                    gate.finished(db, session, call["tool_use_id"], ok,
                                  changed=ok or call.get("tool_name") not in gate.FILE_TOOLS,
                                  shown=ok and output_shows_success(call))
                    if started is not None:
                        command = str((call.get("tool_input") or {}).get("command") or "")
                        note_changes(db, root, session, call["tool_use_id"], gate.redact(command)[:200], started,
                                     listings.get(str(root)))
                finally:
                    store.release(db)
        return "allow", ""
    worst, reasons = "allow", []
    for root in roots:
        db = open_graph(root)
        try:
            decision, verdicts = decide(db, call, root, session)
            reasons += [(v.decision, v.explain()) for v in verdicts if v.decision != "allow"]
        finally:
            store.release(db)  # let the next hook call, maybe running in parallel, have the store at once
        worst = max(worst, decision, key=ORDER.get)
    if worst in ("allow", "ask") and call.get("tool_name") == "Bash" and call.get("tool_use_id"):
        # Note when the call was checked, before it runs, and what git does not track then, so the files and
        # folders it changes or makes can be found once it ran.
        import time
        note = started_file(session, call["tool_use_id"])
        try:
            started = time.time()
            listings = {str(root): untracked_listing(root) for root in roots}
            note.parent.mkdir(parents=True, exist_ok=True)
            note.write_text(json.dumps({"started": started, "listings": listings}))
        except OSError:
            pass
    # The reason that decided the answer comes first: a block before an ask, an ask before a step to do first, in
    # the order of ORDER (worst first); reasons of the same weight keep the order of the call.
    reasons.sort(key=lambda pair: -ORDER[pair[0]])
    return worst, "\n".join(text for _, text in reasons)



def run_hook(extra: list[str]) -> int:
    """`rulegate hook`, kept apart from the argument parser so that no failure, of any kind, ends it without an answer."""
    try:
        if IMPORT_FAILURE is not None:
            raise IMPORT_FAILURE
        if extra:
            raise ValueError(f"rulegate hook takes no arguments, got: {' '.join(extra)}")
        cmd_hook(None)
    except BaseException as error:
        try:
            ask_answer(f"Rulegate could not check this call: {type(error).__name__}: {error}")
        except BaseException:
            pass
    return 0


def say_if_fake() -> None:
    if llm.fake():
        print("A fake model is in use (RULEGATE_FAKE_MODEL is set): its replies are made up on this machine.", file=sys.stderr)


def cmd_read(args: argparse.Namespace) -> None:
    root = Path(args.root).resolve()
    home = Path(args.home).expanduser().resolve() if args.home else Path.home()
    paths = [Path(p) for p in args.files] or reader.discover(root, home)
    if not paths:
        sys.exit(f"No rule files found under {root} or in {home}.")
    missing = [str(p) for p in paths if not p.is_file()] + ([args.replay] if args.replay and not Path(args.replay).is_file() else [])
    if missing:
        sys.exit(f"No such file: {', '.join(missing)}")
    try:
        vocabulary = json.loads(Path(args.vocabulary or reader.DEFAULT_VOCABULARY).read_text())
    except (OSError, ValueError) as error:
        sys.exit(f"The vocabulary could not be read: {error}")
    if problem := reader.vocabulary_problem(vocabulary):
        sys.exit(f"The vocabulary {args.vocabulary or reader.DEFAULT_VOCABULARY} is not one Rulegate can use: {problem}")
    mode = "replay" if args.replay else "record" if args.record else "live"
    model = llm.Recorder(args.replay or args.record, mode)
    say_if_fake()
    try:
        if mode != "replay":
            count = f"{len(paths)} file{'s' if len(paths) != 1 else ''}"
            print(f"Reading {count} with {model.model_name()}; this takes a minute or two.", file=sys.stderr)
        rule_set, proposals, problems = reader.read(paths, vocabulary, model, root, home, args.name, args.accept)
    except llm.ModelError as error:
        sys.exit(str(error))
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(rule_set, indent=2, ensure_ascii=False) + "\n")
    active = [r for r in rule_set["rules"] if r.get("status") != "retired"]
    print(f"Read {len(active)} rules from {len(paths)} file(s) with {model.model_name()} into {out}")
    for p in proposals:
        state = "added" if args.accept else "proposed; add it with --accept"
        print(f"  {p['rule']} may replace {p['replaces']} ({state})")
    for problem in problems:
        print(f"  problem: {problem}")
    for note in reader.widened(rule_set):
        print(f"  check: {note}")
    print(f"Next: rulegate init --rules {out}")


def cmd_health(args: argparse.Namespace) -> None:
    if args.rules:
        # A committed rule set, checked on its own (CI, pre-commit): loaded into a store in memory, with the
        # rule files it names looked up from --root.
        root = Path(args.root).resolve()
        db = store.connect(":memory:")
        store.load_file(db, args.rules)
    else:
        root = find_root() or sys.exit("No .rulegate folder here.")
        db = open_graph(root)
    drift = reader.drift([dict(r) for r in db.execute(queries.get("health/rule_lines"))], root)
    found = len(drift)
    results = []  # (check name, advice, rule id, message) for --sarif
    if drift:
        print(f"rule files and graph disagree ({len(drift)})\n  Run rulegate read again, or fix the file.")
        for row in drift:
            print(f"  - {row['where']}  {row['rule'] or ''}  {row['problem']}")
            results.append(("rule files and graph disagree", "Run rulegate read again, or fix the file.", row["rule"],
                            f"{row['where']}: {row['problem']}", row["where"]))
        print()
    for name, advice, rows in health.run(db):
        if not rows:
            continue
        found += len(rows)
        print(f"{name} ({len(rows)})\n  {advice}")
        for row in rows:
            print("  - " + "  ".join(f"{k}: {v}" for k, v in row.items()))
            said = "  ".join(f"{k}: {v}" for k, v in row.items() if k != "rule")
            results.append((name, advice, row.get("rule"), f"{name}. {said}".rstrip(". ") + f". {advice}", None))
        print()
    empty = not db.execute(queries.get("rule_count")).single()["n"]
    if empty:
        # A rule set with no rules is a setup mistake (an init that failed), not a healthy one.
        print("No rules are loaded, so every tool call is asked about. Run: rulegate init --rules <file>")
    else:
        loose = health.flag_only(db)
        if loose:
            # A note, not a problem: the bare command often does something else (sed without -i only prints).
            print(f"commands read as a kind only with a flag ({len(loose)})\n  Without the flag the command is not "
                  "read as this kind. If it does the same without one (git reset COMMIT is --mixed), add the bare "
                  "command to the kind's commands in the vocabulary.")
            for kind, command, flags in loose:
                print(f"  - {kind}: {command} (only with {flags})")
            print()
        print(f"{found} problem(s) found." if found else "No problems found.")
    if args.sarif:
        Path(args.sarif).parent.mkdir(parents=True, exist_ok=True)
        Path(args.sarif).write_text(json.dumps(health.sarif(db, results, root, args.rules), indent=1) + "\n")
        print(f"Wrote {args.sarif} ({len(results)} result{'s' if len(results) != 1 else ''}).")
    if empty or (args.strict and found):
        sys.exit(1)


def cmd_why(args: argparse.Namespace) -> None:
    root = find_root() or sys.exit("No .rulegate folder here.")
    info = health.why(open_graph(root), args.rule)
    if not info:
        sys.exit(f"No rule named {args.rule}.")
    author = f" ({info['author']})" if info["author"] else ""
    print(f"{info['text']}\n  effect: {info['effect']}   written: {info['created']}   at: {info['at']}{author}")
    labels = [
        ("applies in", "scopes"), ("covers", "governs"), ("because", "because_of"), ("after the action", "after_action"),
        ("replaces", "replaces"), ("replaced by", "replaced_by"), ("exceptions", "exceptions"),
        ("is an exception to", "exception_to"), ("other rules from the same cause", "same_cause"),
    ]
    for label, key in labels:
        for item in info[key]:
            print(f"  {label}: {item}")
    print(f"  decided {info['times_used']} action(s) so far")


def cmd_log(args: argparse.Namespace) -> None:
    root = find_root() or sys.exit("No .rulegate folder here.")
    rows = open_graph(root).execute(
        queries.get("log"),
        {"session": args.session},
    )
    for r in rows:
        print(f"{r['session']} #{r['seq']:<3} {r['verdict']:<8} {r['kind']:<18} {r['target'] or '.':<32} {', '.join(r['rules'])}")


def cmd_whatif(args: argparse.Namespace) -> None:
    root = find_root() or sys.exit("No .rulegate folder here. Run: rulegate init --rules <file>")
    try:
        scenarios = json.loads(Path(args.steps).read_text())
    except (OSError, ValueError) as error:
        sys.exit(f"{args.steps}: {error}")
    db = open_graph(root)
    with tempfile.TemporaryDirectory() as work:
        try:
            result = whatif.run(db, scenarios, args.without, Path(work))
        except whatif.WhatIfError as error:
            sys.exit(str(error))
    changed = result["changed"]
    print(f"Without {', '.join(result['without'])}, {len(changed)} of {result['steps']} tool calls are decided differently"
          + (":" if changed else "."))
    where = [f"{c['session']} #{c['step'] + 1}" for c in changed]
    left = max([len(w) for w in where] + [0])
    width = max([len(c["text"][:60]) for c in changed] + [0])
    for w, c in zip(where, changed):
        print(f"  {w:<{left}}  {c['text'][:60]:<{width}}  {gate.HEADS[c['before']]} -> {gate.HEADS[c['after']]}")
    n = result["counts"]
    print(f"Rolled back: the store holds {n['nodes']} nodes and {n['relationships']} relationships, as before.")


def cmd_learn(args: argparse.Namespace) -> None:
    root = find_root() or sys.exit("No .rulegate folder here. Run: rulegate init --rules <file>")
    db = open_graph(root)
    mode = "replay" if args.replay else "record" if args.record else "live"
    model = llm.Recorder(args.replay or args.record, mode)
    say_if_fake()
    try:
        result = learn.learn(db, root, args.correction, args.session, model)
    except (learn.LearnError, llm.ModelError) as error:
        sys.exit(str(error))
    rule = result["rule"]
    print(f"Added {rule['id']}: {rule['text']}  ({rule['effect']}, {', '.join(rule['governs'])}, in {rule['scope']})")
    print(f"  written to {result['file']}:{rule['line']}, drafted by {model.model_name()}")
    if result["action"]:
        print(f"  tied to the action it came from: {result['action']['text']}")
    for name, rows in result["problems"]:
        if name != "conflict":
            print(f"  health: {name} ({len(rows)})")
    if result["conflicts"]:
        print("It disagrees with:")
        for other in result["conflicts"]:
            print(f"  {other['id']}: {other['text']}")
        choices = {}
        for other in result["conflicts"]:
            choice = args.link
            if not choice and sys.stdin.isatty():
                print(f"For {other['id']}:\n  1. the new rule replaces it\n  2. the new rule is an exception to it\n  3. keep both, and ask every time")
                choice = {"1": "replaces", "2": "exception"}.get(input("  Choose 1, 2 or 3: ").strip(), "both")
            choices[other["id"]] = choice or "both"
        learn.link(db, root, result, choices)
        for other_id, choice in choices.items():
            print({"replaces": f"  It replaces {other_id}.", "exception": f"  It is an exception to {other_id}.",
                   "both": f"  It and {other_id} both stay; Rulegate will ask whenever they both apply."}[choice])


def cmd_mcp(args: argparse.Namespace) -> None:
    root = find_root()
    mcp.main(root, os.environ.get("RULEGATE_DB") or (str(Path(root) / ".rulegate" / "graph") if root else ""))


def cmd_install(args: argparse.Namespace) -> None:
    install.run(args.dir, yes=args.yes)


def main(argv: list[str] | None = None) -> int | None:
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv[:1] == ["hook"] and argv[1:] not in (["-h"], ["--help"]):
        return run_hook(argv[1:])
    if IMPORT_FAILURE is not None:
        raise IMPORT_FAILURE
    parser = argparse.ArgumentParser(prog="rulegate", description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("read", help="read AGENTS.md, CLAUDE.md and memory notes into a rule set (needs a model, or --replay)")
    p.add_argument("files", nargs="*", help="default: every AGENTS.md and CLAUDE.md under --root, and the agent folders in --home")
    p.add_argument("--root", default=".", help="the repository root (default: here)")
    p.add_argument("--home", help="the folder that stands for ~ (default: your home folder)")
    p.add_argument("--name", help="the repository's name (default: the root folder's name)")
    p.add_argument("--vocabulary", help="action and resource kinds as JSON (default: the built-in list)")
    p.add_argument("--out", default=".rulegate/rules.json")
    p.add_argument("--accept", action="store_true", help="add the replacements that are only proposed")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--record", metavar="FILE", help="save the model's reply to FILE")
    group.add_argument("--replay", metavar="FILE", help="use a saved reply instead of the model (no key)")
    p.set_defaults(fn=cmd_read)

    p = sub.add_parser("init", help="load a rule set into .rulegate/graph")
    p.add_argument("--rules", required=True)
    p.add_argument("--dir", default=".")
    p.set_defaults(fn=cmd_init)

    p = sub.add_parser("check", help="check a shell command, or a file with --tool Read|Write|Edit")
    p.add_argument("command")
    p.add_argument("--tool", choices=["Read", "Write", "Edit"])
    p.add_argument("--describe", action="store_true", help="the command is plain words, such as \"wipe the build output and push\"")
    p.add_argument("--session", default="default")
    p.add_argument("--show-cypher", action="store_true", help="also list every Cypher statement Relate ran, with its parameters, rows and time")
    p.set_defaults(fn=cmd_check)

    p = sub.add_parser("hook", help="Claude Code PreToolUse hook (reads JSON on stdin)")
    p.set_defaults(fn=cmd_hook)

    p = sub.add_parser("health", help="list conflicts and stale rules")
    p.add_argument("--rules", metavar="FILE", help="check this rule set on its own, in memory (no rulegate init needed)")
    p.add_argument("--root", default=".", help="with --rules: the folder its rule files are in (default: here)")
    p.add_argument("--sarif", metavar="FILE", help="also write the problems as SARIF, for GitHub code scanning")
    p.add_argument("--strict", action="store_true", help="exit 1 when any problem is found")
    p.set_defaults(fn=cmd_health)

    p = sub.add_parser("why", help="show where a rule came from and what it is tied to")
    p.add_argument("rule")
    p.set_defaults(fn=cmd_why)

    p = sub.add_parser("log", help="show checked actions")
    p.add_argument("--session")
    p.set_defaults(fn=cmd_log)

    p = sub.add_parser("whatif", help="decide a list of tool calls with and without a rule, in a transaction that is rolled back")
    p.add_argument("--without", action="append", required=True, metavar="RULE", help="a rule id to switch off (repeatable)")
    p.add_argument("--steps", required=True, help="the tool calls, as a scenarios.json file (sessions of steps)")
    p.set_defaults(fn=cmd_whatif)

    p = sub.add_parser("learn", help="turn a correction into a rule tied to the action it came from (needs a model, or --replay)")
    p.add_argument("correction")
    p.add_argument("--session", default="default")
    p.add_argument("--link", choices=["replaces", "exception", "both"], help="how to settle a conflict without being asked")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--record", metavar="FILE", help="save the model's reply to FILE")
    group.add_argument("--replay", metavar="FILE", help="use a saved reply instead of the model (no key)")
    p.set_defaults(fn=cmd_learn)

    p = sub.add_parser("mcp", help="serve the rule store over MCP (Relate's server plus three named questions)")
    p.set_defaults(fn=cmd_mcp)

    p = sub.add_parser("install", help="add the hook and the MCP server to an agent's project settings")
    p.add_argument("--agent", choices=["claude-code"], required=True)
    p.add_argument("--dir", default=".")
    p.add_argument("--yes", action="store_true", help="write without asking (the change is still shown)")
    p.set_defaults(fn=cmd_install)

    args = parser.parse_args(argv)
    try:
        args.fn(args)
    except store.RuleSetError as error:
        sys.exit(str(error))


if __name__ == "__main__":
    main()
