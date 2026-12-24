"""Turn a path and a kind into an Action: the rules in force there, what the file held, and what is not known."""

from __future__ import annotations

import hashlib
import os
import re

from .. import gate, queries, scripts, search
from .actions import Action
from .paths import SCRATCH_KINDS, WALK_LIMIT, expand, glob_files, matching, relative, scratch_path
from .programs import ACTION_LIMIT, ASSIGNMENT, DEVICES, PROCSUB, argv_matches, git_sub, has_flag, strip_wrappers
from .rewrites import (
    DEPENDENCY_FILE, adds_dependency, awk_in_place, prints_nothing, sed_backup_suffix, sed_edit, sed_in_place,
    sed_quiet, sed_script, sed_substitute, sed_takes_out,
)
from .syntax import made_by_mktemp
from .tools import INFO_FLAGS, SQL_CLIENTS, archive_sources, metadata_only, read_only

# The session's writes of a file that ran, in order: whether the file was clean before each, and a hash
# of what a Write or Edit left in it.
SESSION_WRITES = """
MATCH (:Session {id: $session})-[:DID]->(a:Action)-[:IS]->(:ActionKind {id: $kind})
WHERE a.target = $target AND (a.verdict = 'allow' OR a.ran = true) AND NOT coalesce(a.failed, false)
RETURN a.clean AS clean, a.leaves AS leaves, a.seq AS seq
ORDER BY seq
"""

# An ex command that deletes every line: %d, 1,$d, g/^/d (in a | or line-break separated script).
EX_DELETE_ALL = re.compile(r"(?:^|[|\n:])\s*(?:%|1\s*,\s*\$|0\s*,\s*\$|g/\^?/|g/\.\*/|g/\^\.\*\$?/)\s*d(?:e(?:l(?:e(?:t(?:e)?)?)?)?)?\s*(?:$|[|\n])")

GIT_INDEX_ONLY = {"add", "stage", "status", "commit", "tag", "log", "diff", "show", "branch", "fetch", "notes",
                  }

# Folders that only ever hold a tool's cache, made again when it is gone.
TOOL_CACHES = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox", ".nox", ".parcel-cache",
               ".turbo", ".hypothesis", ".eslintcache", ".coverage", "htmlcov", "coverage.xml", ".nyc_output",
               ".pytype", ".dmypy.json", ".stylelintcache"}

PRINTS_ONLY = {"echo", "printf", "true", "false", ":", "test", "[", "[["}
# Shell builtins that only show the shell's own state: `history` lists past commands, it rewrites nothing.
SHELL_LOOKS = {"history", "jobs", "dirs"}
# Options that make a program say what it would do instead of doing it (or list what there is).
PREVIEW_OPTIONS = {"--dry", "--dry-run", "--dryrun", "--check", "--list", "--noop", "--no-op", "--what-if",
                   "--simulate", "--preview"}
# Subcommands that only show what a change would do (`terraform plan -destroy` destroys nothing).
PREVIEW_COMMANDS = [["terraform", "plan"], ["tofu", "plan"], ["terragrunt", "plan"], ["tf", "plan"],
                    ["terragrunt", "run-all", "plan"], ["pulumi", "preview"], ["helm", "diff"], ["kubectl", "diff"],
                    ["cdk", "diff"], ["cdk", "synth"], ["sam", "validate"]]
# Option words that name housekeeping of the program's own state, not the action a kind names: `--prune` drops
# remote-tracking refs that are gone, `--overwrite` replaces a label's old value.
OWN_STATE_OPTION_WORDS = {"prune", "overwrite"}
# A word shaped like a command-line option: -f, --force, --mode=wipe (not "- some text").
OPTION_WORD = re.compile(r"-{1,2}[A-Za-z][\w-]*(?:=.*)?", re.S)

# git commands whose lost changes git_discards reads file by file.
GIT_DISCARDS = {"checkout", "restore", "reset", "switch", "stash", "clean"}


class ActionRecorder:
    # --- actions ------------------------------------------------------------

    def names_guarded_path(self, tokens: list[str], cwd: str) -> None:
        """An unknown program that names a path a rule guards (data/orders, db/migrations) is asked about.

        Rulegate cannot tell what `nuke-tool data` does to data, so when a rule forbids changing what is
        there, or requires a step first, it asks instead of letting it through. Rules for every file in
        the repository are left out (see queries/guarded.cypher), and so are programs that only read.
        """
        if (read_only(tokens) or metadata_only(tokens) or git_sub(tokens) in GIT_DISCARDS
                or git_sub(tokens) in GIT_INDEX_ONLY):
            # It only reads, git_discards has read what it throws away, or it changes only the index and
            # refs and no file in the work tree (git add, commit, tag, fetch; git_stages reads what it stages).
            return
        if self.sql_read and os.path.basename(tokens[0]) in SQL_CLIENTS:
            return  # the SQL it runs was read (runs_strings, database_client)
        guarded = None
        words = tokens[1:]
        copied = archive_sources(tokens)
        if copied and not any(w in ("-m", "--move", "-sdel", "--remove-source-files") or w.startswith("--delete")
                              for w in words) and not (os.path.basename(tokens[0]) == "zip" and has_flag(words, "-m")):
            # An archive or copy only reads its sources (simple() read them): only where it writes is checked.
            words = [w for w in words if w not in copied[0] and w not in copied[1]]
        for word in words:
            if word.startswith("-") or "$" in word or "`" in word or "://" in word:
                continue
            for path in expand(word, cwd):
                target, full = relative(path, cwd, self.root)
                if full and os.path.lexists(full) and self.guarded(target, full):
                    guarded = target or "."
                    break
                # A link (or another hard-linked name) to a guarded place is that place.
                if full and os.path.lexists(full):
                    real = os.path.realpath(full)
                    root = os.path.realpath(self.root)
                    others = [real] + self.other_links(real)
                    for other in others:
                        if other.startswith(root + os.sep):
                            inside = os.path.relpath(other, root)
                            if inside != target and self.guarded(inside, other):
                                guarded = inside
                                break
                    if guarded:
                        break
            if guarded:
                break
        if guarded:
            self.add_unknown(" ".join(tokens), f"{os.path.basename(tokens[0])} is not a command Rulegate knows, and "
                             f"it names {guarded}, where a rule forbids changes or wants a step first; "
                             "ask before running it")

    def guarded(self, target: str, full: str) -> bool:
        """True when a rule from queries/guarded.cypher reaches this path: the path is in its folder or
        of its kind of file, or, for a rule about deleting, the folder holds such a place or file."""
        if self._guarded is None:
            self._guarded = [dict(r) for r in self.db.execute(queries.get("guarded"))]
        if not self._guarded or target.startswith("/"):
            return False
        folder = os.path.isdir(full) and not os.path.islink(full)
        own = set(matching(target, self.resources))
        held = set(self.resource_kinds(target, full)[0]) if folder else own
        for rule in self._guarded:
            only = set(rule["only_for"] or [])
            if only:
                if only & own or (rule["removes"] and only & held):
                    return True
            elif target == rule["path"] or target.startswith(rule["path"] + "/"):
                return True
            elif folder and rule["removes"] and (target == "" or rule["path"].startswith(target + "/")):
                return True
        return False

    def in_force(self, kind: str, targets: list[str]) -> bool:
        """True when a rule that forbids, asks about or requires a step before `kind` reaches one of the targets."""
        for target in targets:
            resources = matching(target, self.resources)
            params = {"scope": gate.scope_of(self.db, target), "kind": kind, "target": target, "subtree": False,
                      "resources": resources, "all_resources": resources, "destinations": []}
            for rule in self.db.execute(gate.APPLICABLE, params):
                if rule["effect"] in gate.RESTRICTIVE and not rule["superseded_by"]:
                    return True
        return False

    def named_after_kind(self, tokens: list[str], cwd: str | None = None) -> None:
        """An unknown program whose name or options name an action a rule restricts is asked about.

        `purge-cache build/` or `tool --force-push` is not a command any kind lists,
        but its words say what it does; allowing it in silence would let a renamed
        script slip past the rules. Only a kind's leading verbs count ("delete,
        remove or erase ..." gives delete, remove, erase), with their common
        synonyms, and only for kinds an active rule restricts.
        """
        name = os.path.basename(tokens[0])
        if name in PRINTS_ONLY or name in SHELL_LOOKS:
            return  # echo, printf, true, test: what they are given is text to print or compare, not what they do
        options = [t for t in tokens[1:] if OPTION_WORD.fullmatch(t) and t not in INFO_FLAGS]
        if any(t.split("=", 1)[0].lower() in PREVIEW_OPTIONS for t in options):
            return  # `dvc repro --dry`, `tool --dry-run`, `tool --list`: it says what it would do and does nothing
        if any(argv_matches(tokens, lead) for lead in PREVIEW_COMMANDS):
            return  # `terraform plan -destroy` shows what a destroy would do and changes nothing
        said = re.split(r"[-_.=]+", name.lower())
        for token in options:
            # Only a word shaped like an option counts (--purge, -f, --mode=wipe); quoted text that starts
            # with a dash ("- delete old rows") is data the program is given. An option that turns something
            # off (--no-rebase, --no-verify) says the program does not do it, and options that only tidy the
            # program's own state (--prune drops stale remote refs, --overwrite replaces a label's value) say
            # nothing about the action a kind names.
            if token.lower().startswith(("--no-", "--without-", "--skip-")):
                continue
            words = [w for w in re.split(r"[-_.=]+", token.lower()) if w]
            said += [w for w in words if w not in OWN_STATE_OPTION_WORDS]
        roots = {search.stem(word) for word, _ in search.widened(" ".join(w for w in said if w), programs=False)}
        hits = [kind for kind, verbs in self.verbs.items() if roots & verbs]
        if hits and cwd is not None:
            # Only a kind a rule restricts where this command works counts: `eslint --fix` says "write",
            # and writes are restricted only in db/migrations, so it is asked about only there.
            targets = self.existing_paths(tokens[1:], cwd) or [relative(".", cwd, self.root)[0]]
            hits = [kind for kind in hits if self.in_force(kind, targets)]
        if hits:
            self.add_unknown(" ".join(tokens), f"{name} is not a command Rulegate knows, and its words say "
                             f"{' or '.join(sorted(hits))}; ask before running it")

    def add(self, kind: str, raw_path: str, cwd: str, text: str, unknown: str = "", subtree: bool | None = None,
            _followed: bool = False, follow: bool = False) -> None:
        text = self.shown(text)
        self.acted += 1
        if self.acted > ACTION_LIMIT:
            if not self.too_much:
                self.too_much = True
                self.add_unknown(text, "the command acts on too many files to check one by one; ask before running it")
            return
        if "://" in raw_path:
            target, full = raw_path, None
        else:
            target, full = relative(raw_path, cwd, self.root)
            if self.unknown_cwd and not os.path.isabs(os.path.expanduser(raw_path)) and kind in self.located_kinds():
                # Run in a folder Rulegate cannot work out: the path was read from the top of the repository, and
                # if that meets no rule, the call is asked about (Action.fallback).
                self.unknown_used.setdefault(self.unknown_cwd, text)
        if full and full in self.carries and kind in ("data.export", "publish") and not _followed:
            # A bundle or archive this call made (git bundle create f --all; scp f host:) sends what it holds.
            for path in self.carries[full]:
                self.add(kind, path, self.root, text, unknown, subtree=False, _followed=True)
        if full and made_by_mktemp(full):
            return  # the fresh file or folder `$(mktemp)` made for this call: no one else's, and gone after
        given = subtree
        exists = bool(full) and os.path.lexists(full)
        if full and kind == self.kind_for_tool("Write") and full not in self.written:
            self.written[full] = None  # written here in a way whose text is not known (cp, mv ...)
        if subtree is None:
            subtree = bool(full) and os.path.isdir(full) and not os.path.islink(full)
        any_kinds, all_kinds = self.resource_kinds(target, full if subtree and full else None)
        action = Action(kind, target, exists, any_kinds, all_kinds, subtree, unknown, text,
                        after=list(self.assured), runs=not self.missing, part=self.part,
                        throwaway=gate.in_temp(target, self.root),
                        clean=self.clean_before(kind, target, full, exists, subtree),
                        scratch=not unknown and scratch_path(target, all_kinds),
                        holds=self.files_held(kind, target, full, subtree),
                        destinations=list(self.destinations))
        if action in self.actions:
            # The same action twice in one command (`tee -a f` reading its own flags, nbconvert's --inplace
            # and its output name) is one action: it meets the same rules, and listing it twice says nothing.
            return
        if self.missing:
            self.unsure.add(len(self.actions))
        self.actions.append(action)
        if subtree and full and full != self.root and (self.root + os.sep).startswith(full.rstrip(os.sep) + os.sep):
            # A folder above the repository (rm -rf .., rm -rf /) holds the whole repository, so the
            # repository's own rules apply as well as those for outside it.
            self.add(kind, self.root, self.root, text, unknown, subtree=True)
        elif full and not _followed:
            # A symbolic link (ord -> data/orders, up -> ..) acts on the place it points to, so that
            # place meets its own rules too.
            # Deleting a link by its own name (rm ord) removes only the link, so there only the
            # folders above it are followed; with a trailing slash, or for any other action, the link is too.
            # A delete that empties or cuts what the name holds (truncate, shred, : > link) goes through
            # the link to the file it points to (`follow`).
            only_parents = kind.split(".")[0] == "delete" and not raw_path.endswith("/") and not follow
            resolved = (os.path.join(os.path.realpath(os.path.dirname(full)), os.path.basename(full))
                        if only_parents else os.path.realpath(full))
            real = os.path.relpath(resolved, os.path.realpath(self.root))
            if os.path.normpath(real) != os.path.normpath(os.path.relpath(full, self.root)):
                place = os.path.normpath(os.path.join(self.root, real))
                if not self.same_rules_outside(target, place, subtree):
                    self.add(kind, place, self.root, text, unknown, subtree=given, _followed=True)
            if kind.split(".")[0] != "read" and kind != self.kind_for_tool("Read") and not only_parents:
                # A hard link is the same file under another name: what is done to its content is done
                # to the file under every name, so a name the rules keep meets its rules too.
                for other in self.other_links(full):
                    self.add(kind, other, self.root, text, unknown, subtree=given, _followed=True)

    HELD_FILES = 200  # files a deleted folder is looked through for, at most (see files_held)

    def made_in_call(self, full: str) -> bool:
        """True when an earlier command of this call writes the path or something inside it, or the path is
        inside a folder it makes (the call's own files, there by the time the delete runs)."""
        inside = full.rstrip(os.sep) + os.sep
        return any(w == full or w.startswith(inside) or full.startswith(w.rstrip(os.sep) + os.sep)
                   for w in self.written)

    def files_held(self, kind: str, target: str, full: str | None, subtree: bool) -> list[str] | None:
        """For a delete of a folder in the repository: the files in it (Action.holds), or None."""
        if (kind.split(".")[0] != "delete" or not subtree or not full or not target or target.startswith("/")
                or not os.path.isdir(full) or os.path.islink(full)):
            return None
        found = []
        for dirpath, dirnames, filenames in os.walk(full):
            dirnames[:] = sorted(d for d in dirnames if d not in (".git", ".rulegate"))
            for name in sorted(filenames):
                found.append(relative(os.path.join(dirpath, name), self.root, self.root, case=False)[0])
                if len(found) > self.HELD_FILES or not self.spend():
                    return None
        return found

    CLEAN_CHECKS = 20  # files a call asks git about at most (see clean_before)

    def clean_before(self, kind: str, target: str, full: str | None, exists: bool, subtree: bool) -> bool | None:
        """For a write of a file in the repository: True when git has it with no uncommitted changes before the
        write, False when it has some (or git does not track it), None when that is not looked at. The first
        write of a file in a session records it, so undoing the file later (`git checkout -- FILE`) is known to
        throw away only what the session itself changed."""
        if (kind != self.kind_for_tool("Write") or not exists or subtree or not full or target.startswith("/")
                or not os.path.isfile(full) or self.clean_checks >= self.CLEAN_CHECKS):
            return None
        self.clean_checks += 1
        found = self.git(os.path.dirname(full), "status", "--porcelain", "-z", "--untracked-files=all", "--",
                         os.path.basename(full))
        if not isinstance(found, str):
            return None
        return found == ""

    def own_changes_only(self, path: str, top: str) -> bool:
        """True when the session's first write of the file found it with no uncommitted changes: throwing
        its changes away now loses only what the session changed."""
        if not self.session:
            return False
        target, _ = relative(path, top, self.root)
        kind = self.kind_for_tool("Write")
        if not kind or target.startswith("/"):
            return False
        try:
            rows = list(self.db.execute(SESSION_WRITES, {"session": self.session, "kind": kind,
                                                         "target": gate.redact(target)}))
        except Exception:  # an older store without the record of it
            return False
        if not rows or rows[0]["clean"] is not True or not rows[-1]["leaves"]:
            return False
        # The file must still hold what the session's last Write or Edit left: a change made since by
        # anyone else would be lost too.
        try:
            with open(os.path.join(self.root, target), "rb") as handle:
                now = hashlib.sha256(handle.read()).hexdigest()
        except OSError:
            return False
        return now == rows[-1]["leaves"]

    def same_rules_outside(self, target: str, place: str, subtree: bool) -> bool:
        """True when a path outside the repository and the place it resolves to meet the same rules.

        On macOS /tmp is a link to /private/tmp, so every path under it resolves somewhere else.
        Outside the repository the only scope is "/", so two such paths differ only in the
        resources they match; when those are the same, the second action would just repeat the first.
        """
        other, other_full = relative(place, self.root, self.root)
        if not (target.startswith("/") and other.startswith("/")):
            return False
        walk = subtree and os.path.isdir(other_full)
        return (self.resource_kinds(target, target if walk else None)
                == self.resource_kinds(other, other_full if walk else None))

    def add_unknown(self, text: str, reason: str) -> None:
        self.actions.append(Action("", "", True, [], [], False, reason, self.shown(text), after=list(self.assured)))

    def replaced(self, paths: list[str], cwd: str, text: str) -> None:
        """Emptying or replacing a file that exists loses what was in it: it is read as the delete
        `rm FILE` is in the vocabulary, as well as the write it is. A pattern (data/*.csv) is each file it names."""
        for path in [p for given in paths for p in glob_files(given, cwd)]:
            if path in DEVICES or path.startswith(("/dev/fd/", "&")) or PROCSUB.search(path) or "$" in path:
                continue
            _, full = relative(path, cwd, self.root)
            if not full or not os.path.isfile(full):
                continue
            for kind, _, _ in self.match(["rm", path]):
                self.add(kind["id"], path, cwd, text, follow=True)

    def data_replaced(self, paths: list[str], cwd: str, text: str) -> None:
        """Writing over the whole of a file that holds data a rule forbids deleting (customer data) loses
        that data: it is read as the delete as well as the write. For any other file it is an edit."""
        for path in [p for given in paths for p in glob_files(given, cwd)]:
            if path in DEVICES or path.startswith(("/dev/", "&")) or PROCSUB.search(path) or "$" in path:
                continue
            target, full = relative(path, cwd, self.root)
            if not full or not os.path.isfile(full):
                continue
            # The file it writes over is the one a link points to, and every other name of it (a hard link).
            real, _ = relative(os.path.realpath(full), self.root, self.root)
            real = os.path.relpath(os.path.realpath(full), os.path.realpath(self.root)) if \
                os.path.realpath(full).startswith(os.path.realpath(self.root) + os.sep) else real
            names = [target, real] + [relative(o, self.root, self.root)[0] for o in self.other_links(full)]
            for kind, _, _ in self.match(["rm", path]):
                if any(self.delete_forbidden(kind["id"], name) for name in dict.fromkeys(names)):
                    self.add(kind["id"], path, cwd, text, follow=True)

    def other_links(self, full: str) -> list[str]:
        """The other names of a file with more than one hard link, among the places the rules keep (the
        folders their rules name and the folders their kinds of file live in); [] for any other file."""
        try:
            info = os.stat(full)
        except OSError:
            return []
        if not os.path.isfile(full) or info.st_nlink <= 1:
            return []
        if self._guarded is None:
            self._guarded = [dict(r) for r in self.db.execute(queries.get("guarded"))]
        folders = {rule["path"] for rule in self._guarded if rule["path"] and not rule["path"].startswith("/")}
        for _, globs in self.resources:
            for pattern in globs:
                head = re.split(r"[*?\[]", pattern, maxsplit=1)[0]
                folders.add(os.path.dirname(head) if "/" in head else "")
        found = []
        for folder in sorted(folders or {""}):
            top = os.path.join(self.root, folder) if folder else self.root
            if not os.path.isdir(top):
                continue
            for dirpath, dirnames, filenames in os.walk(top):
                dirnames[:] = [d for d in dirnames if d not in (".git", ".rulegate", "node_modules")]
                if not self.spend(len(filenames) + len(dirnames)):
                    return found
                for name in filenames:
                    other = os.path.join(dirpath, name)
                    try:
                        same = os.path.samestat(os.lstat(other), info)
                    except OSError:
                        continue
                    if same and os.path.normpath(other) != os.path.normpath(full) and other not in found:
                        found.append(other)
        return found

    def delete_forbidden(self, kind: str, target: str) -> bool:
        """True when a rule forbids this delete for the kind of file the target is (customer data)."""
        resources = matching(target, self.resources)
        if not resources:
            return False
        params = {"scope": gate.scope_of(self.db, target), "kind": kind, "target": target, "subtree": False,
                  "resources": resources, "all_resources": resources, "destinations": []}
        return any(rule["effect"] == "forbid" and rule["narrowed"] and not rule["superseded_by"]
                   for rule in self.db.execute(gate.APPLICABLE, params))

    def rewrites(self, tokens: list[str], cwd: str, producer: list[str] | None, stdin_file: str | None,
                 body: str | None, here: list[str]) -> None:
        """Programs that write a whole file: tee FILE, sort -o FILE, and ex or vim with a script that
        deletes every line (`ex -sc '%d|x' f`, `vim -c '%d' -c wq f`). Only the delete is added here: as
        programs no kind lists, an unknown program on a guarded path is asked about already."""
        program = os.path.basename(tokens[0])
        text = " ".join(tokens)
        if program == "sed" and sed_in_place(tokens[1:]):
            # In place, a sed that prints only some lines (-n), deletes lines (d) or blanks text (s/x//)
            # takes data out of the file: for kept data that is its delete.
            script, files = sed_script(tokens[1:])
            suffix = sed_backup_suffix(tokens[1:])
            write = self.kind_for_tool("Write")
            if suffix and "*" not in suffix and "/" not in suffix and write:
                # sed -i.bak keeps the old text in FILE.bak: a file the call makes (the session's own).
                for path in [p for given in files for p in glob_files(given, cwd)]:
                    if "$" not in path and "`" not in path:
                        self.add(write, path + suffix, cwd, text)
            if script is None or sed_quiet(tokens[1:]) or sed_takes_out(script):
                self.data_replaced(files, cwd, text)
            extended = any(t in ("-E", "-r", "--regexp-extended") or (t.startswith("-") and not t.startswith(
                "--") and set(t[1:]) & {"E", "r"}) for t in tokens[1:])
            for path in [p for given in files for p in glob_files(given, cwd)]:
                full = os.path.normpath(os.path.join(cwd, os.path.expanduser(path)))
                if not DEPENDENCY_FILE.search(full) or not os.path.isfile(full):
                    continue
                old = self.read_text(full, cwd)
                new = sed_edit(script, old, extended) if script is not None and old is not None else None
                if new is None or adds_dependency(full, old, new) is not False:
                    # A line added to requirements.txt adds a package; a script that cannot be read may.
                    self.appends_dependency(path, cwd, text)
            if script is not None and not sed_quiet(tokens[1:]):
                # What the file holds after s/old/new/ is known: code run later in the call (an import
                # by pytest) reads that text, not a file Rulegate cannot read.
                extended = any(t in ("-E", "-r", "--regexp-extended") or (t.startswith("-") and not t.startswith(
                    "--") and set(t[1:]) & {"E", "r"}) for t in tokens[1:])
                for path in [p for given in files for p in glob_files(given, cwd)]:
                    full = os.path.normpath(os.path.join(cwd, os.path.expanduser(path)))
                    if full in self.written or not os.path.isfile(full) or "$" in path:
                        continue
                    old = self.read_text(full, cwd)
                    new = sed_substitute(script, old, extended) if old is not None else None
                    if new is not None:
                        self.written[full] = new
        if program in scripts.AWK_NAMES and awk_in_place(tokens):
            _, _, words = scripts.awk_program(tokens)
            files = [w for w in words if not ASSIGNMENT.match(w)]
            self.data_replaced(files, cwd, text)
            write = self.kind_for_tool("Write")
            for path in files:
                if write:
                    self.add(write, path, cwd, text)
        if program == "tee":
            files = [t for t in tokens[1:] if not t.startswith("-")]
            if any(t in ("-a", "--append") for t in tokens[1:]):
                return
            nothing = (producer is not None and prints_nothing(strip_wrappers(producer))) or \
                (producer is None and body is None and not here and stdin_file in DEVICES)
            if nothing:
                self.replaced(files, cwd, text)
            else:
                self.data_replaced(files, cwd, text)
        elif program == "sort":
            args = tokens[1:]
            out = next((args[i + 1] for i, a in enumerate(args[:-1]) if a in ("-o", "--output")), None)
            out = out or next((a.split("=", 1)[1] for a in args if a.startswith("--output=")), None)
            out = out or next((a[2:] for a in args if a.startswith("-o") and len(a) > 2), None)
            if not out:
                return
            inputs = [a for i, a in enumerate(args) if not a.startswith("-") and a != out
                      and not (i and args[i - 1] in ("-o", "--output", "-k", "-t", "-S", "-T", "--key",
                                                     "--field-separator", "--buffer-size", "--temporary-directory"))]
            if inputs and all(a in DEVICES for a in inputs) or (not inputs and stdin_file in DEVICES):
                self.replaced([out], cwd, text)
            elif out not in inputs:
                self.data_replaced([out], cwd, text)
        elif program in ("ex", "vi", "vim", "nvim", "view", "gvim", "mvim"):
            commands, files, args = [], [], tokens[1:]
            at = 0
            while at < len(args):
                word = args[at]
                if word in ("-c", "--cmd", "-S") and at + 1 < len(args):
                    commands.append(args[at + 1])
                    at += 2
                    continue
                if word.startswith("-c") and len(word) > 2 and word[1] == "c" and word[2] != "-":
                    commands.append(word[2:])
                elif word.startswith("-sc"):
                    commands.append(word[3:] or (args[at + 1] if at + 1 < len(args) else ""))
                    at += 1 if word == "-sc" else 0
                elif word.startswith("+"):
                    commands.append(word[1:])
                elif not word.startswith("-"):
                    files.append(word)
                at += 1
            given = body if body is not None else (here[-1] if here else None)
            if given is not None and program == "ex" or (given is not None and "-s" in args):
                commands.append(given)
            if any(EX_DELETE_ALL.search(c) for c in commands):
                self.replaced(files, cwd, text)

    def resource_kinds(self, target: str, folder: str | None) -> tuple[list[str], list[str]]:
        """(kinds any touched file has, kinds every touched file has)."""
        own = matching(target, self.resources)
        parts = target.strip("/").split("/")
        if not target.startswith("/") and (set(parts) & TOOL_CACHES or parts[-1].startswith(".coverage.")):
            # A tool's own cache folder (.mypy_cache, __pycache__) is a cache whatever the vocabulary's globs say.
            own = sorted(set(own) | {rid for rid, _ in self.resources if rid in SCRATCH_KINDS})
        if folder is None:
            return own, own
        found, every = set(own), None
        prefix = "" if target == "" else target.rstrip("/") + "/"
        if not target.startswith("/"):
            for rid, globs in self.resources:
                if any(g.startswith(prefix) for g in globs if prefix):
                    found.add(rid)
        count = 0
        for dirpath, dirnames, filenames in os.walk(folder):
            dirnames[:] = [d for d in dirnames if d != ".rulegate"]
            for name in filenames + dirnames:
                count += 1
                if count > WALK_LIMIT or not self.spend():
                    return sorted({rid for rid, _ in self.resources}), sorted(own)
                rel, _ = relative(os.path.join(dirpath, name), self.root, self.root, case=False)
                kinds = set(matching(rel, self.resources))
                found |= kinds
                if name in filenames:
                    every = kinds if every is None else every & kinds
        every = set() if every is None else every
        return sorted(found), sorted(every | set(own))
