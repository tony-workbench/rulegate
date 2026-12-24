"""The reader of one tool call. Classifier holds what is known while a call is read; its parts are in the other modules."""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
from collections.abc import Sequence
from pathlib import Path

from .. import queries
from ..queries import Db
from .actions import Action
from .commands import CommandReader
from .data import DataPrograms
from .effects import ProgramEffects
from .git import GitCommands
from .paths import _LISTINGS, matching, named_by_glob, relative
from .programs import lead_verbs
from .recording import ActionRecorder
from .rewrites import DEPENDENCY_FILE, adds_dependency
from .runners import TaskRunners
from .scripting import ScriptReader
from .shell import ShellReader

# How much one tool call may cost to check: entries looked at on disk (by find, and by a delete of a folder).
# Past it, as past ACTION_LIMIT (programs.py), the call is asked about instead of read further.
WORK_LIMIT = 20000

REQUIRED_KINDS = "MATCH (:Rule)-[:REQUIRES]->(k:ActionKind) RETURN DISTINCT k.id AS id"

# Files a session wrote with calls that ran (or are allowed to run).
SESSION_WRITTEN = """
MATCH (:Session {id: $session})-[:DID]->(a:Action)-[:IS]->(:ActionKind {id: $kind})
WHERE (a.verdict = 'allow' OR a.ran = true) AND NOT coalesce(a.failed, false)
RETURN DISTINCT a.target AS target
"""

# File types a search can be kept to (ripgrep's --type, Grep's type), by the endings of their files.
SEARCH_TYPES = {"py": [".py", ".pyi"], "python": [".py", ".pyi"], "js": [".js", ".jsx", ".mjs", ".cjs", ".vue"],
                "ts": [".ts", ".tsx", ".mts", ".cts"], "json": [".json"], "md": [".md", ".markdown", ".mdx"],
                "markdown": [".md", ".markdown", ".mdx"], "rust": [".rs"], "go": [".go"], "java": [".java"],
                "c": [".c", ".h"], "cpp": [".cpp", ".cc", ".cxx", ".hpp", ".hh", ".h"], "css": [".css", ".scss"],
                "html": [".html", ".htm"], "yaml": [".yml", ".yaml"], "toml": [".toml"], "sh": [".sh", ".bash"],
                "ruby": [".rb"], "rb": [".rb"], "sql": [".sql"], "csv": [".csv"], "txt": [".txt"]}

# Options of grep and ripgrep that take a value (long, and short letters).
GREP_VALUES = {"--regexp", "--file", "--max-count", "--after-context", "--before-context", "--context", "--directories",
               "--devices", "--include", "--exclude", "--exclude-dir", "--exclude-from", "--label", "--binary-files",
               "--group-separator"}
GREP_LETTER_VALUES = set("efmABCdD")
RG_VALUES = {"--regexp", "--file", "--glob", "--iglob", "--type", "--type-not", "--max-count", "--after-context",
             "--before-context", "--context", "--max-columns", "--max-depth", "--threads", "--encoding",
             "--type-add", "--type-clear", "--replace", "--pre", "--pre-glob", "--ignore-file", "--sort", "--sortr",
             "--color", "--colors", "--path-separator", "--context-separator", "--field-match-separator",
             "--field-context-separator", "--max-filesize", "--dfa-size-limit", "--regex-size-limit", "--engine",
             "--hostname-bin", "--hyperlink-format"}
RG_LETTER_VALUES = set("efgtTmABCMdjEr")


class Classifier(ShellReader, ProgramEffects, ScriptReader, DataPrograms, CommandReader, TaskRunners, GitCommands, ActionRecorder):
    def __init__(self, db: Db, root: Path | str) -> None:
        self.root = os.path.normpath(str(root))
        rows = db.execute(queries.get("kinds"))
        self.kinds = [
            {"id": r["id"], "tools": r["tools"] or [], "commands": json.loads(r["commands"] or "[]"), "target": r["target"],
             "description": r["description"] or ""}
            for r in rows
        ]
        watched = {r["id"] for r in db.execute(queries.get("watched_kinds"))}
        self.verbs = {k["id"]: lead_verbs(k["description"]) for k in self.kinds if k["id"] in watched}
        self.resources = [(r["id"], r["globs"] or []) for r in db.execute(queries.get("resources"))]
        self.scope_paths = [r["path"] for r in db.execute(queries.get("scope_paths"))]
        self.db = db
        self.actions = []
        self.variables = {}  # NAME -> the words it holds, from `for NAME in ...` or `NAME=value`; None if unknown
        self.functions = {}  # shell functions a script defines: name -> body
        self.heredocs = []   # here-document bodies in this call, by the number their placeholder carries
        self.heredoc_quoted = []  # for each body, whether its end word was quoted (then $ in it is not expanded)
        self.written = {}    # full path -> the text a command earlier in this call writes to it; None if unknown
        self.aliases = {}    # aliases defined in this call: name -> the text it stands for
        self.live = set()    # words that still hold a $ or ` the shell expands when it runs
        self.procsubs = []   # process substitutions <(cmd) and >(cmd): (direction, cmd)
        self.work = WORK_LIMIT  # entries left to look at on disk before the call is asked about
        self.assured = []    # actions (by index) that have surely worked before the command being read runs
        self.unsure = set()  # actions whose command's success does not say they worked
        self.missing = False  # the command being read runs a program file that is not there
        self.part = 0        # the simple command being read, counted over the whole call
        self.made_commits = False  # an earlier git command of the call makes commits (see nothing_to_rebase)
        self.destinations = []  # where the command being read copies files off the machine (export_destinations)
        self.parts = 0
        self.acted = 0       # actions on files added so far
        self.too_much = False
        self.stashed = []    # (repository, files) whose changes `git stash` in this call put in the stash
        self.stash_asks = []  # (stashed entry, text, why): kept data the owner changed that a stash takes away
        self.dirstack = []   # folders pushd left, for popd
        self.over_pending = None  # (cwd, text) of a git command that changes files only git knows
        self.git_settings = {}  # git settings set in this call (git config KEY VALUE), lower-case key -> value
        self.session = None  # the session the call belongs to, when the call names it
        self._session_written = None  # full paths files were written to earlier in the session
        self._guarded = None  # rules that guard one folder or kind of file, read when first needed
        self._required = None  # kinds some rule requires first (a backup), read when first needed
        self._protected = None  # whether a place such a rule guards is in the repository, read when first needed
        self.imported = set()  # local modules read for this call (import x), by full path
        self.clean_checks = 0  # files git was asked about for clean_before
        self.tool_leaves = None  # the text a Write or Edit leaves in its file, when it can be worked out
        self.pipe_stages = []  # the commands before the one being read in its pipeline
        self.diff_outputs = {}  # full path -> (git diff words, folder) for a file `git diff > FILE` writes in this call
        self.sql_read = False  # the database client being read runs SQL that was read in full
        self.skipped = 0  # paths rm -f was given that are not there
        self.typed = set()  # the words of the shell command as it was typed (not worked out from other commands)
        self.pipefail = False  # `set -o pipefail` ran earlier in this call: a pipeline fails when any command does
        # The folder a cd, pushd or -C option moved to when Rulegate cannot work it out ("$REPO_ROOT"): the command
        # being read runs there, and its paths are read from the top of the repository instead (see settle).
        self.unknown_cwd = None
        self.unknown_used = {}  # such folders whose commands acted on paths: folder -> the command, for the ask
        self._located = None  # kinds a rule restricts in one folder or for one kind of file (located_kinds)
        self.oldpwd = None   # the folder the last cd left, for `cd -` and $OLDPWD; None when not known
        self.carries = {}    # full path -> files a bundle or archive made in this call holds (git bundle, tar -cf)
        _LISTINGS.clear()

    # --- tool calls ---------------------------------------------------------

    def tool(self, call: dict) -> list[Action]:
        cwd = call.get("cwd") or self.root
        self.session = call.get("session_id") or None
        name = call.get("tool_name") or ""
        tool_input = call.get("tool_input")
        if not name or not isinstance(tool_input, dict):
            self.add_unknown(name or "(no tool)", "the tool call has no tool name or no input")
            return self.actions
        if name == "Bash":
            command = tool_input.get("command")
            if not isinstance(command, str):
                self.add_unknown("Bash", "the shell call has no command")
            else:
                self.typed = set(re.findall(r"[^\s'\"`;|&()<>]+", command))
                self.shell(command, cwd)
                for entry, text, why in self.stash_asks:
                    if any(entry is kept for kept in self.stashed):
                        self.add_unknown(text, why)  # still in the stash when the call ends: not popped or dropped
                for folder, text in self.unknown_used.items():
                    self.add_unknown(text, f"the command changes to a folder Rulegate cannot work out: {folder}; its "
                                     "paths were read from the top of the repository, where no rule stops them, but "
                                     "they may lead somewhere a rule does, so ask before running it")
                    self.actions[-1].fallback = True
            for at, action in enumerate(self.actions):
                action.sure = action.runs and at not in self.unsure
            return self.actions
        path = tool_input.get("file_path") or tool_input.get("notebook_path") or tool_input.get("path")
        kinds = [k for k in self.kinds if name in k["tools"]]
        if name in ("Glob", "Grep") and kinds:
            self.search_tool(name, tool_input, str(path or "."), cwd, kinds)
            return self.actions
        if path and kinds:
            self.file_tool_replaces(name, tool_input, str(path), cwd)
            for kind in kinds:
                start = len(self.actions)
                self.add(kind["id"], str(path), cwd, f"{name} {path}")
                if self.tool_leaves is not None:
                    for action in self.actions[start:]:
                        if action.clean is not None:
                            action.leaves = hashlib.sha256(self.tool_leaves.encode()).hexdigest()
        elif kinds:  # a known tool with no path works in the current folder (Grep, Glob)
            for kind in kinds:
                self.add(kind["id"], ".", cwd, name, subtree=True)
        elif path:
            self.add_unknown(f"{name} {path}", f"{name} is not a known tool, and it touches {path}")
        else:
            self.add_unknown(name, f"{name} is not a known tool, so what it touches cannot be read")
        return self.actions

    def file_tool_replaces(self, name: str, tool_input: dict, path: str, cwd: str) -> None:
        """A Write or Edit that leaves a file that had text in it empty deletes what was there; a Write
        of new text over a file of data (customer data) replaces that data. Both are read as the delete
        as well as the write."""
        text = f"{name} {path}"
        if name == "NotebookEdit" and tool_input.get("edit_mode") != "insert":
            # A cell of a notebook that holds kept data is replaced or deleted: data is lost.
            self.data_replaced([path], cwd, text)
            return
        if name in ("Edit", "MultiEdit"):
            edits = tool_input.get("edits") if name == "MultiEdit" else [tool_input]
            # An edit that takes text out of a file of kept data (customer data) deletes that much of it,
            # even when the text is not found as written (then the edit fails, but it was meant to).
            if isinstance(edits, list) and any(
                    isinstance(e, dict) and isinstance(e.get("old_string"), str) and isinstance(e.get("new_string"), str)
                    and e["old_string"] and e["old_string"] not in e["new_string"] for e in edits):
                self.data_replaced([path], cwd, text)
        if name not in ("Write", "Edit", "MultiEdit"):
            return
        _, full = relative(path, cwd, self.root)
        if full and name == "Write" and not os.path.lexists(full) and DEPENDENCY_FILE.search(full) \
                and isinstance(tool_input.get("content"), str) and adds_dependency(full, "", tool_input["content"]):
            self.appends_dependency(path, cwd, f"{name} {path}")  # a new requirements.txt that lists packages
        if not full or not os.path.isfile(full):
            return
        self.tool_leaves = None
        old = self.read_text(full, cwd)
        if old is None:
            old = "\0binary"  # not text: any Write replaces it whole
        if name == "Write":
            new = tool_input.get("content")
            if not isinstance(new, str):
                return
        else:
            edits = tool_input.get("edits") if name == "MultiEdit" else [tool_input]
            if not isinstance(edits, list):
                return
            new = old
            for edit in edits:
                if not isinstance(edit, dict) or not isinstance(edit.get("old_string"), str) \
                        or not isinstance(edit.get("new_string"), str) or not edit["old_string"]:
                    return
                if edit["old_string"] not in new:
                    return  # the edit fails, and changes nothing
                new = (new.replace(edit["old_string"], edit["new_string"]) if edit.get("replace_all")
                       else new.replace(edit["old_string"], edit["new_string"], 1))
        text = f"{name} {path}"
        self.tool_leaves = new  # what the file holds once the tool has run
        if DEPENDENCY_FILE.search(full) and adds_dependency(full, old, new):
            # Writing a new package into requirements.txt, pyproject.toml or package.json adds it, as
            # `pip install` does; an edit that adds none (a comment, a version, another table) does not.
            self.appends_dependency(path, cwd, text)
        if old and not new.strip() and old.strip():
            self.replaced([path], cwd, text)
        elif name == "Write" and new != old:
            self.data_replaced([path], cwd, text)

    def search_tool(self, name: str, tool_input: dict, path: str, cwd: str, kinds: list[dict]) -> None:
        """Glob lists file names and reads no file, so only the folder it lists is acted on. Grep reads
        the files ripgrep would search: a file it is given, or, in a folder, the files (hidden ones too, as
        Claude Code runs ripgrep with --hidden) not left out by .gitignore that its glob and type let
        through; a file its glob names is searched even when .gitignore leaves it out (see search_reads)."""
        text = f"{name} {tool_input.get('pattern', '')}".strip()
        _, full = relative(path, cwd, self.root)
        if name == "Glob" or not full or not os.path.isdir(full):
            for kind in kinds:
                self.add(kind["id"], path, cwd, text, subtree=False)
            return
        globs = tool_input.get("glob")
        types = tool_input.get("type")
        pattern = tool_input.get("pattern")
        for kind in kinds:
            # Claude Code runs ripgrep with --hidden: hidden files are searched, .gitignore still leaves files out.
            self.search_reads(kind["id"], [path], cwd, text, hidden=True, ignored=False,
                              includes=[globs] if isinstance(globs, str) and globs else [],
                              types=[types] if isinstance(types, str) and types else [],
                              pattern=pattern if isinstance(pattern, str) else None,
                              ignore_case=bool(tool_input.get("-i")), regex=True)

    def search_reads(self, kind: str, paths: list[str], cwd: str, text: str, hidden: bool, ignored: bool,
                     includes: list[str] = (), excludes: Sequence[str] = (), exclude_dirs: Sequence = (),
                     types: Sequence = (), pattern: str | None = None, ignore_case: bool = False, regex: bool = False,
                                        fixed: bool = False, invert: bool = False,
                     listing: bool = False) -> None:
        """A search over folders (Grep, grep -r, rg, git grep) reads the files it searches, and prints
        only the lines that match. Each folder is read at its own place; inside it, a file the rules
        single out (a secret, customer data) is read when the search reaches it: when it is not hidden
        (unless `hidden`), not left out by .gitignore (unless `ignored`), let through by the include
        and exclude patterns and the types, and the pattern may match a line of it. A pattern that
        surely matches no line of the file prints nothing of it. A file named outright is read as any
        read is."""
        for path in paths:
            target, full = relative(path, cwd, self.root)
            if not full or not os.path.isdir(full):
                self.add(kind, path, cwd, text)
                continue
            if self.resources and self.resource_kinds(target, full)[1]:
                # A folder whose every file is of a kind the rules single out (data/raw) is searched for
                # what it holds: a read of all of it, whatever the pattern finds.
                self.add(kind, path, cwd, text)
                continue
            self.add(kind, path, cwd, text, subtree=False)
            if not self.resources:
                continue
            aimed = False
            found = self.searched_files(full, hidden, ignored, includes, excludes, exclude_dirs, types)
            if found is None:
                # Too many entries to walk: git lists the files much faster, with .gitignore applied the same way.
                found = self.listed_search_files(full, hidden, ignored, includes, excludes, exclude_dirs, types)
            if found is None:
                self.add_unknown(text, "the search reaches too many files to check one by one; ask before running it")
                continue
            for file in found:
                if listing or (not aimed and not invert and pattern is not None
                               and self.matches_no_line(pattern, file, ignore_case, regex, fixed)):
                    continue
                self.add(kind, file, cwd, text)

    def searched_files(self, folder: str, hidden: bool, ignored: bool, includes: list[str], excludes: Sequence[str],
                       exclude_dirs: Sequence, types: Sequence) -> list[str] | None:
        """Full paths of the files under `folder` a search reaches that the rules single out; None when
        there are too many entries to look at."""
        skipped = set() if ignored else self.ignored_paths(folder)
        found = []
        for dirpath, dirnames, filenames in os.walk(folder):
            dirnames[:] = sorted(d for d in dirnames if d != ".git" and (hidden or not d.startswith("."))
                                 and os.path.join(dirpath, d) not in skipped
                                 and not any(fnmatch.fnmatch(d, x) for x in exclude_dirs))
            if not self.spend(len(dirnames) + len(filenames)):
                return None
            for name in filenames:
                file = os.path.join(dirpath, name)
                if ((not hidden and name.startswith(".")) or file in skipped) and \
                        not named_by_glob(name, os.path.relpath(file, folder), includes):
                    continue  # ripgrep searches a hidden or ignored file a glob (-g .env) names
                if self.search_keeps(file, folder, includes, excludes, types):
                    found.append(file)
        return found

    def search_keeps(self, file: str, folder: str, includes: list[str], excludes: Sequence[str],
                     types: Sequence) -> bool:
        """True when a search reaches this file and the rules single it out: of a kind of file a rule names,
        let through by the include and exclude patterns and the types."""
        name = os.path.basename(file)
        rel, _ = relative(file, self.root, self.root, case=False)
        if not matching(rel, self.resources):
            return False
        if any(fnmatch.fnmatch(name, x) for x in excludes):
            return False
        inside = os.path.relpath(file, folder)
        if includes and not any(fnmatch.fnmatch(name, x) or fnmatch.fnmatch(inside, x)
                                or fnmatch.fnmatch(inside, x.removeprefix("**/")) for x in includes):
            return False
        extensions = [e for t in types for e in SEARCH_TYPES.get(t, [])]
        if extensions and not any(t not in SEARCH_TYPES for t in types) and not name.lower().endswith(tuple(extensions)):
            return False
        return True

    def listed_search_files(self, folder: str, hidden: bool, ignored: bool, includes: list, excludes: Sequence,
                            exclude_dirs: Sequence, types: Sequence) -> list[str] | None:
        """searched_files for a folder too big to walk, from git's list of its files: those git tracks and
        those it does not, leaving out what .gitignore leaves out (unless `ignored`, or a glob names it).
        None outside a repository."""
        args = ["ls-files", "-z", "--cached", "--others"] + ([] if ignored or includes else ["--exclude-standard"])
        listed = self.git(folder, *args)
        if not isinstance(listed, str):
            return None
        found = []
        for rel in dict.fromkeys(p for p in listed.split("\0") if p):
            parts = rel.split("/")
            if not hidden and any(part.startswith(".") for part in parts[:-1]):
                continue
            if not hidden and parts[-1].startswith(".") and not named_by_glob(parts[-1], rel, includes):
                continue
            if exclude_dirs and any(fnmatch.fnmatch(d, x) for d in parts[:-1] for x in exclude_dirs):
                continue
            file = os.path.normpath(os.path.join(folder, rel))
            if self.search_keeps(file, folder, includes, excludes, types):
                found.append(file)
        return found

    def search_command(self, tokens: list[str], cwd: str, producer: list[str] | None = None) -> bool:
        """`grep -r PATTERN [PATH...]` and `rg PATTERN [PATH...]` read the files they search (search_reads).
        grep reads hidden and ignored files too; rg leaves them out unless --hidden, -u or --no-ignore
        say otherwise. Returns False for a grep that searches only the files it names (no -r)."""
        program = os.path.basename(tokens[0])
        rg = program == "rg"
        values = RG_VALUES if rg else GREP_VALUES
        letters = RG_LETTER_VALUES if rg else GREP_LETTER_VALUES
        options, words, rest = [], [], list(tokens[1:])
        while rest:
            word = rest.pop(0)
            if word == "--":
                words += rest
                break
            if word.startswith("--"):
                name, eq, value = word.partition("=")
                if name in values and not eq:
                    value = rest.pop(0) if rest else ""
                options.append((name, value))
            elif word.startswith("-") and len(word) > 1:
                at = 1
                while at < len(word):
                    letter = "-" + word[at]
                    if word[at] in letters:
                        options.append((letter, word[at + 1:] or (rest.pop(0) if rest else "")))
                        break
                    options.append((letter, ""))
                    at += 1
            else:
                words.append(word)
        names = [name for name, _ in options]
        if not rg and not ({"-r", "-R", "--recursive", "--dereference-recursive"} & set(names)
                           or ("-d", "recurse") in options or ("--directories", "recurse") in options):
            return False
        if rg and any(n in ("--pre",) for n in names):
            self.add_unknown(" ".join(tokens), "rg --pre runs a program on every file it searches, which Rulegate "
                             "cannot read; ask before running it")
        given = [v for n, v in options if n in ("-e", "--regexp")]
        from_file = [v for n, v in options if n in ("-f", "--file")]
        listing = rg and "--files" in names
        if not given and not from_file and words and not listing:
            given, words = [words[0]], words[1:]
        read = self.kind_for_tool("Read")
        if read is None:
            return True
        for file in from_file:
            self.add(read, file, cwd, " ".join(tokens))
        if not words and rg and producer:
            return True  # rg with no folder searches what is piped into it
        unrestricted = names.count("-u")  # -u leaves .gitignore out, -uu hidden files too
        hidden = not rg or "--hidden" in names or "-." in names or unrestricted >= 2
        ignored = not rg or unrestricted >= 1 or any(n in ("--no-ignore", "--no-ignore-vcs") for n in names)
        pattern = given[0] if len(given) == 1 and not from_file else None
        self.search_reads(read, words or ["."], cwd, " ".join(tokens), hidden=hidden, ignored=ignored,
                          includes=[v for n, v in options if n in ("--include", "-g", "--glob", "--iglob")
                                    and not v.startswith("!")],
                          excludes=[v for n, v in options if n == "--exclude"]
                          + [v[1:] for n, v in options if n in ("-g", "--glob", "--iglob") and v.startswith("!")],
                          exclude_dirs=[v for n, v in options if n == "--exclude-dir"],
                          types=[v for n, v in options if n in ("-t", "--type")],
                          pattern=pattern, ignore_case=any(n in ("-i", "-y", "--ignore-case") for n in names)
                          or rg and any(n in ("-S", "--smart-case") for n in names),
                          regex=rg, fixed=any(n in ("-F", "--fixed-strings") for n in names) or program == "fgrep",
                          invert=any(n in ("-v", "--invert-match") for n in names), listing=listing)
        return True

    def ignored_paths(self, folder: str) -> set[str]:
        """Full paths of the files and folders under `folder` that .gitignore leaves out (git's own list)."""
        listed = self.git(folder, "ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--directory")
        if not listed:
            return set()
        found = [p for p in listed.split("\0") if p]
        # git gives a folder whose every file is ignored (config/ with only config/.env.prod) as the folder, though the
        # folder itself is not ignored: a glob that names the file (-g '.env*') then reaches it.
        folders = [p for p in found if p.endswith("/")]
        ignored = self.git(folder, "-c", "core.quotePath=false", "check-ignore", "--", *folders) if folders else None
        if ignored is not None:  # False when it names none of them
            itself = set((ignored or "").splitlines())
            found = [p for p in found if not p.endswith("/") or p in itself]
        return {os.path.normpath(os.path.join(folder, p)) for p in found}

    def matches_no_line(self, pattern: str, file: str, ignore_case: bool, regex: bool, fixed: bool) -> bool:
        """True when the pattern surely matches no line of the file: plain text not in it, or (for a
        ripgrep pattern) a regular expression Python reads the same way that finds nothing."""
        text = self.read_text(file, os.getcwd())
        if text is None or not pattern:
            return False
        plain = fixed or re.fullmatch(r"[\w\s,:=/@%-]*", pattern) is not None
        if plain:
            return (pattern.lower() not in text.lower()) if ignore_case else (pattern not in text)
        if not regex or "[:" in pattern or "\\p" in pattern or "\\P" in pattern:
            return False
        try:
            found = re.search(pattern, text, re.M | (re.I if ignore_case else 0))
        except (re.error, RecursionError):
            return False
        return found is None

    def session_written(self) -> set[str]:
        """Full paths of files written earlier in this session (by calls that ran), from its history."""
        if self._session_written is None:
            found = set()
            kind = self.kind_for_tool("Write")
            if self.session and kind:
                try:
                    rows = list(self.db.execute(SESSION_WRITTEN, {"session": self.session, "kind": kind}))
                except Exception:  # an older store without a history: nothing was written
                    rows = []
                for row in rows:
                    target = row["target"] or ""
                    found.add(target if target.startswith("/") else os.path.normpath(os.path.join(self.root, target)))
            self._session_written = found
        return self._session_written

    def required_kinds(self) -> set[str]:
        """The kinds of action some rule requires before another (backup, review)."""
        if self._required is None:
            self._required = {r["id"] for r in self.db.execute(REQUIRED_KINDS)}
        return self._required

    def kind_for_tool(self, tool: str) -> str | None:
        return next((k["id"] for k in self.kinds if tool in k["tools"]), None)


def classify(db: Db, call: dict, root: str) -> list[Action]:
    """Actions for one tool call: {"tool_name", "tool_input", "cwd"}."""
    return Classifier(db, root).tool(call)
