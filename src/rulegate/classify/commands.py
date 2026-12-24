"""One simple command against the vocabulary in the graph, and the files find, fd and other listings give it."""

from __future__ import annotations

import fnmatch
import os
import re
import shlex

from .. import gate, scripts
from .actions import Action
from .code import CODE_READERS, DELETE_CALL, READ_ONLY_READERS, WRITE_CALL, in_place
from .paths import LISTED_FILES, expand, matching, pick, relative
from .programs import (
    ACTION_LIMIT, FIND_RUNS, RUN_TIME_ONLY, VARIABLE, argv_matches, forced, git_sub, has_flag, operands,
    strip_wrappers,
)
from .rewrites import DEPENDENCY_FILE
from .syntax import closing_bracket, code_arguments, inline_code, split_commands
from .tools import (
    archive_sources, builds_only, export_sources, fd_files, fd_parts, fetches_from_internet, find_files,
    formatter_excludes, metadata_only, resets_in_place, stays_on_this_machine, uploaded_files,
)

# Calls in code that fetch a URL (Python's urllib, requests, httpx, wget; huggingface_hub; Node's fetch, https.get).
CODE_DOWNLOADS = re.compile(r"\b(?:urlretrieve|urlopen|requests\.(?:get|post|request)|httpx\.(?:get|stream|Client)|"
                            r"wget\.download|hf_hub_download|snapshot_download|fetch|https?\.get)\s*\(")
LOOPBACK_URL = re.compile(r"://(?:localhost|127\.0\.0\.1|\[::1\]|0\.0\.0\.0)[:/'\"]")

# Programs whose delete takes away the name it is given: for a link, the link and not the file it points
# to. Any other delete (truncate, shred) acts on what the name holds, through a link.
UNLINKS = {"rm", "unlink", "rmdir", "trash", "trash-put", "gio", "mv", "git", "rimraf", "del", "del-cli", "shx",
           "find", "rsync", "srm", "docker", "docker-compose", "podman"}

CODE_WALKS = re.compile(r"\b(?:walk|rglob|glob|iglob|iterdir|scandir|listdir|readdirSync|readdir)\s*\(")
CODE_OPENS = re.compile(r"\b(?:open|read_text|read_bytes|readFileSync|readFile|File\.read|IO\.read)\s*\(")


class CommandReader:
    def command(self, tokens: list[str], cwd: str, files: list[str] | None = None, unknown: str = "") -> None:
        """Classify a plain command. `files` are the files it acts on when another command listed them."""
        found = self.match(tokens) if tokens else []
        if found and stays_on_this_machine(tokens):
            # `curl localhost:8000/health`, `git clone ../other`: nothing comes from the internet.
            found = [(kind, used, pattern) for kind, used, pattern in found if kind["id"] != "network.download"]
        if found and uploaded_files(tokens):
            # `curl -F f=@x URL`, `curl -T x URL`: an upload, read as files leaving the machine (leaves_machine),
            # not a download.
            found = [(kind, used, pattern) for kind, used, pattern in found if kind["id"] != "network.download"]
        if found and os.path.basename(tokens[0]) in ("rsync", "scp") and fetches_from_internet(tokens):
            # `rsync -a host:/data ./data` copies from another machine: its sources are not files here, so
            # nothing here is read or sent off (it is a download, see Classifier.simple).
            found = [(kind, used, pattern) for kind, used, pattern in found if pattern.get("targets") != "all_but_last"]
        if found and resets_in_place(tokens):
            # `git reset --hard` with no commit (or HEAD) moves no branch: it throws away uncommitted changes,
            # which git_discards reads file by file, and rewrites no history.
            found = [(kind, used, pattern) for kind, used, pattern in found if pattern.get("argv") != ["git", "reset"]]
        for kind, used, pattern in found:
            self.command_as(kind, used, pattern, tokens, cwd, files, unknown)
        if tokens and not found and files is None:
            self.unlisted(tokens, cwd)

    def unlisted(self, tokens: list[str], cwd: str) -> None:
        """A program no kind lists (wc, awk, sqlite3, python -c ...) still reads the files it names.

        Only files the rules single out by resource (secrets, patient data) are
        added, as reads, so `wc -l data/raw/intake.csv` meets the rule on patient
        records while `wc -l src/app.py` stays an ordinary command.
        """
        code = inline_code(tokens)
        given = code_arguments(tokens) if code is not None else []
        if code is not None and (RUN_TIME_ONLY.fullmatch(code) or code in self.live):
            self.add_unknown(" ".join(tokens), f"{os.path.basename(tokens[0])} runs code a variable or another command "
                             "holds, which is only known when it runs; ask before running it")
            return
        if code is not None:
            language = scripts.INTERPRETERS[scripts.program_name(tokens[0])].language
            if language not in scripts.READERS:
                self.add_unknown(" ".join(tokens), f"{os.path.basename(tokens[0])} runs {language} code, which "
                                 "Rulegate cannot read; ask before running it")
                return
            self.dotenv_reads(language, code, tokens, cwd)
            if CODE_DOWNLOADS.search(code) and re.search(r"(?:https?|ftp)://", code) and not LOOPBACK_URL.search(code):
                # urllib.request.urlretrieve(url, f), requests.get(url) ...: a download, as curl is.
                for kind, _, _ in self.match(["curl", "https://example.org"]):
                    self.add(kind["id"], ".", cwd, " ".join(tokens))
            effects = scripts.code_effects(language, code, given, None, cwd)
            self.code_extras(effects, "the code given on the command line", tokens, cwd)
            if effects.imports:
                # `python3 -c 'import scratch.w'` runs scratch/w.py: local modules are read as script files are.
                self.follow_imports(language, effects.imports, None, [cwd, self.root], given, tokens, cwd, 1, 0)
            if effects.write_unclear and self.protected_here():
                self.add_unknown(" ".join(tokens), f"the code given on the command line: {effects.write_unclear}, "
                                 "and a rule keeps files in this repository from being changed; ask before running it")
            reader = CODE_READERS.get(language)
            commands = reader(code, given) if reader else None
            understood = bool(commands)  # the reader read every statement of it
            unclear_code = None
            if not commands:
                # Longer code is read the way a script file is: each delete on a path it names or is given.
                lines, unclear_code = effects.lines + (effects.writes or []), effects.unclear
                commands = lines or None
            # Code whose every write the reader followed to a named file (open(p, 'w'), writeFileSync(p)) is read
            # by those writes, as `cmd > FILE` is: an edit of an ordinary file, a delete of kept data.
            known_writes = (language in ("python", "node") and bool(effects.writes) and not effects.write_unclear
                            and not effects.unclear and not effects.dynamic)
            changes = in_place(tokens, language) or (not understood and not known_writes
                                                     and bool(WRITE_CALL.search(code)))
            if commands and not unclear_code and not changes:
                # The code only deletes named files (shutil.rmtree('dist')), so it is read as the
                # shell commands that do the same, and the vocabulary says what those are.
                for line in commands:
                    self.shell(line, cwd, 1)
                return
            read_only_reader = READ_ONLY_READERS.get(language)
            if read_only_reader and not commands and not unclear_code and not changes:
                named = read_only_reader(code, given)
                if named is not None:
                    # The code only reads: each file it names is read, so a rule on reading it still holds.
                    for target in self.existing_paths(named, cwd):
                        self.shell(f"cat -- {shlex.quote(target)}", self.root, 1)
                    read = self.kind_for_tool("Read")
                    if read and CODE_WALKS.search(code) and CODE_OPENS.search(code):
                        # It walks folders (os.walk, rglob) and opens what it finds: each file there a rule
                        # singles out (a .env) that its glob lets through is read.
                        patterns = [w for w in named if any(ch in w for ch in "*?[") and "/" not in w.strip("*/")]
                        for folder in dict.fromkeys(w for w in named if w in (".", "./", "..") or (
                                not any(ch in w for ch in "*?[") and os.path.isdir(os.path.join(cwd, w)))):
                            self.search_reads(read, [folder], cwd, " ".join(tokens), hidden=True, ignored=True,
                                              includes=patterns)
                    return
            for line in commands or []:
                self.shell(line, cwd, 1)
            if unclear_code:
                self.add_unknown(" ".join(tokens), f"the code given on the command line: {unclear_code}, so Rulegate "
                                 "cannot tell what it deletes or runs; ask before running it")
            if changes:
                # It writes over files (perl -pi, open(f, 'w'), writeFileSync): each file it names or is
                # given may be emptied or replaced, which for data a rule keeps is its delete. Files given
                # to perl -i or ruby -i are surely written; the others named may be.
                sure = self.existing_paths(given, cwd) if in_place(tokens, language) else []
                maybe = [t for t in self.existing_paths(re.findall(r"[\w./~-]+", code) + given, cwd) if t not in sure]
                write = self.kind_for_tool("Write")
                for target in sure:
                    if DEPENDENCY_FILE.search(target):
                        # perl -pi over requirements.txt may add a package; what the code leaves is not worked out.
                        self.appends_dependency(target, self.root, " ".join(tokens))
                for target in sure + maybe:
                    self.data_replaced([target], self.root, " ".join(tokens))
                    if write:
                        self.add(write, target, self.root, " ".join(tokens),
                                 unknown="" if target in sure else f"{os.path.basename(tokens[0])} runs code that "
                                 "writes to files, and Rulegate cannot tell which")
                if sure and not maybe and not unclear_code and not WRITE_CALL.search(code):
                    return
        unclear = (f"{os.path.basename(tokens[0])} runs code given on the command line; "
                   "Rulegate cannot tell what the code does to the files it names") if code is not None else ""
        added = self.reads_named_files(tokens, cwd, unclear)
        if code is not None:
            # Files named in the code, and files given to it after the code (python -c CODE path), are
            # the ones the code is likely to act on.
            words = re.findall(r"[\w./~-]+", code) + given
            named = [t for t in self.existing_paths(words, cwd) if t not in added]
            if named:
                self.add_unknown(" ".join(tokens), f"{unclear} ({named[0]})")
            elif DELETE_CALL.search(code):
                # It deletes something it names in a way Rulegate cannot read (a variable, a loop).
                self.add_unknown(" ".join(tokens), f"{unclear}; it calls a delete")
        if builds_only(tokens):
            return
        if code is None and not self.listed_program(tokens) and not export_sources(tokens):
            # (a copy off the machine is read file by file in leaves_machine)
            self.names_guarded_path(tokens, cwd)
        self.named_after_kind(tokens, cwd)

    def existing_paths(self, words: list[str], cwd: str) -> list[str]:
        """Words that name a file or folder that exists, inside the repository or out of it."""
        found = []
        for word in words:
            if word in {".", "..", "/", "~"} or word.startswith("-"):
                continue
            for path in expand(word, cwd):
                target, full = relative(path, cwd, self.root)
                if full and os.path.lexists(full) and target not in found and target not in {"", "."}:
                    found.append(target)
        return found

    def reads_named_files(self, tokens: list[str], cwd: str, unknown: str = "") -> set[str]:
        """Add a read for each named file the rules single out; returns their targets.

        Files named inside code given on the command line get `unknown`, since the
        code may do more to them than read them: a rule on them still blocks, and
        no rule on them gives an ask instead of an allow.
        """
        read = self.kind_for_tool("Read")
        seen = set()
        if not read:
            return seen
        code = inline_code(tokens)
        if code is None and metadata_only(tokens):
            return seen  # `test -f .env`, `stat .env`, `git check-ignore .env`: the name, not the text
        # Files given to code on the command line (python -c CODE FILE) are acted on as the code says.
        words = [(w, unknown if code is not None else "") for w in tokens[1:]]
        if code is None and archive_sources(tokens) is not None:
            words = []  # simple() read what it copies, leaving out what its --exclude patterns name
        if os.path.basename(tokens[0]) == "dd":
            words += [(w[3:], "") for w in tokens[1:] if w.startswith("if=")]  # dd if=FILE reads FILE
        if code is not None:
            words += [(w, unknown) for w in re.findall(r"[\w./~-]+", code)]
        # `for f in .env x.pem; do base64 "$f"; done` reads each file the variable holds.
        words = [(filled, unclear) for word, unclear in words for filled in self.variable_words(word, cwd)]
        for word, unclear in words:
            if word.startswith("-") or "$" in word or "`" in word or "://" in word:
                continue
            for path in expand(word, cwd):
                target, full = relative(path, cwd, self.root)
                if target in seen or not os.path.lexists(full) or not matching(target, self.resources):
                    continue
                seen.add(target)
                self.add(read, path, cwd, " ".join(tokens), unknown=unclear)
        return seen

    def command_as(self, kind: dict, used: int, pattern: dict, tokens: list[str], cwd: str, files: list[str] | None,
                   unknown: str) -> None:
        text = " ".join(tokens)
        if kind["target"] != "args":
            self.add(kind["id"], ".", cwd, text)
            return
        if files is not None:
            for path in files:
                self.add(kind["id"], path, cwd, text)
            return
        if unknown:
            self.add(kind["id"], ".", cwd, text, unknown=unknown, subtree=True)
            return
        every = operands(tokens[used:], tokens[0])
        if os.path.basename(tokens[0]) == "prettier":
            every = [w for w in every if not w.startswith("!")]  # prettier's !patterns leave paths out
        args = pick(every, pattern.get("targets", "all"))
        if pattern.get("into_folder") and len(every) >= 2 and args and self.is_folder(args[0], cwd):
            # `mv a b dir/` writes dir/a and dir/b, not the whole folder.
            args = [os.path.join(args[0], os.path.basename(path.rstrip("/")))
                    for source in every[:-1] for path in expand(source, cwd)]
        if not args:
            if pattern.get("no_args") == "cwd":
                if pattern.get("files"):
                    self.files_inside(kind["id"], ".", pattern["files"], cwd, text, tokens)
                else:
                    self.add(kind["id"], ".", cwd, text)
            elif not every and kind["id"] in self.required_kinds():
                # `./scripts/backup.sh` with no files: what it backs up is up to the script, so it counts for
                # no file; it is kept, marked, so a DO FIRST can say it ran but named nothing.
                if self.missing:
                    self.unsure.add(len(self.actions))
                self.actions.append(Action(kind["id"], "", text=self.shown(text), after=list(self.assured),
                                           runs=not self.missing, part=self.part, place="(no files named)",
                                           names_nothing=True))
            return
        args = [word for arg in args for word in self.variable_words(arg, cwd)]
        renamed_into = None
        if (os.path.basename(tokens[0]) == "mv" and kind["id"].split(".")[0] == "delete" and len(every) >= 2
                and not any(t in ("-t", "--target-directory") or t.startswith("--target-directory=") for t in tokens)):
            renamed_into = every[-1]
        for arg in args:
            if "$" in arg or "`" in arg:
                self.add(kind["id"], ".", cwd, text, unknown=f"{arg} is only known when the shell runs", subtree=True)
                continue
            for path in expand(arg, cwd):
                if self.names_nothing(kind["id"], arg, path, cwd, force=forced(tokens)):
                    continue
                if renamed_into is not None and self.kept_by_rename(path, renamed_into, cwd):
                    # A new name in the same folder keeps the file, but the file under its old name is changed:
                    # an applied migration renamed is an edit of that migration.
                    write = self.kind_for_tool("Write")
                    if write:
                        self.add(write, path, cwd, text)
                    continue
                if pattern.get("files") and self.is_folder(path, cwd):
                    self.files_inside(kind["id"], path, pattern["files"], cwd, text, tokens)
                else:
                    self.add(kind["id"], path, cwd, text, follow=os.path.basename(tokens[0]) not in UNLINKS)

    def files_inside(self, kind: str, folder: str, names: list[str], cwd: str, text: str,
                     tokens: list[str] | None = None) -> None:
        """A command that acts only on some files in a folder (`black .` rewrites the .py files in it).

        The folder itself is acted on at its own place, and each file in it with one of the `names` is
        acted on where rules differ from the folder's own: in a scope of its own below the folder, or in a
        resource kind. So `black .` meets the rules of db/migrations only when a .py file is there.
        """
        target, full = relative(folder, cwd, self.root)
        self.add(kind, folder, cwd, text, subtree=False)
        if not full or not os.path.isdir(full):
            return
        inner = [p for p in self.scope_paths if target == "" or p.startswith(target + "/")]
        left_out = formatter_excludes(tokens) if tokens else None
        for dirpath, dirnames, filenames in os.walk(full):
            dirnames[:] = sorted(d for d in dirnames if d not in (".git", ".rulegate", "node_modules", ".venv"))
            if not self.spend(len(dirnames) + len(filenames)):
                self.add_unknown(text, f"{folder} holds too many files to check one by one; ask before running it")
                return
            for name in sorted(filenames):
                if not any(fnmatch.fnmatch(name, pattern) for pattern in names):
                    continue
                rel, _ = relative(os.path.join(dirpath, name), self.root, self.root, case=False)
                if left_out and left_out(os.path.relpath(os.path.join(dirpath, name), cwd)):
                    continue  # the tool's own option leaves it out (black . --extend-exclude src/api/generated)
                if any(rel.startswith(p + "/") for p in inner) or matching(rel, self.resources):
                    # The tool may leave the file as it is (it is formatted already): a rule that forbids
                    # changing it asks rather than blocks, as the folder named is not the file.
                    start = len(self.actions)
                    self.add(kind, os.path.join(dirpath, name), cwd, text)
                    # What to leave out to run the tool without reaching the file: its innermost folder with
                    # rules of its own, else the file itself (cli.leave_out_command).
                    owner = max((p for p in inner if rel.startswith(p + "/")), key=len, default=rel)
                    for action in self.actions[start:]:
                        action.maybe = True
                        if tokens:
                            action.formatter = list(tokens)
                            action.leave_out = os.path.relpath(os.path.join(self.root, owner), cwd)

    def link_names(self, tokens: list[str], cwd: str) -> None:
        """`ln [-s] TARGET [LINK]`, `ln TARGET... DIR`, `ln -t DIR TARGET...`: each new link is a file the
        command writes, so a link made in this session is the session's own file (`rm link` later)."""
        kind = self.kind_for_tool("Write")
        if not kind:
            return
        args = tokens[1:]
        words = operands(args)
        folder = next((args[i + 1] for i, t in enumerate(args[:-1]) if t in ("-t", "--target-directory")), None)
        folder = folder or next((t.split("=", 1)[1] for t in args if t.startswith("--target-directory=")), None)
        if folder:
            names = [os.path.join(folder, os.path.basename(w.rstrip("/"))) for w in words if w != folder]
        elif len(words) == 1:
            names = [os.path.basename(words[0].rstrip("/"))]
        elif len(words) >= 2:
            last = words[-1]
            into = self.is_folder(last, cwd) and not any(t in ("-T", "--no-target-directory") for t in args) \
                and not (os.path.islink(os.path.join(cwd, last)) and any(
                    t in ("-n", "--no-dereference") or (t.startswith("-") and not t.startswith("--") and "n" in t)
                    for t in args))
            names = [os.path.join(last, os.path.basename(w.rstrip("/"))) for w in words[:-1]] if into else [last]
        else:
            names = []
        for name in names:
            if "$" in name or "`" in name:
                continue
            _, full = relative(name, cwd, self.root)
            if full and os.path.lexists(full):
                continue  # replacing a name that is there is read by replaced_files (ln -f)
            self.add(kind, name, cwd, " ".join(tokens))

    def kept_by_rename(self, source: str, dest: str, cwd: str) -> bool:
        """True when `mv SOURCE DEST` only gives a file a new name where the same rules hold, as `git mv`
        does: DEST is not there (nothing is written over), both are in the same folder of the repository,
        and the file is the same kind of file under either name. A folder counts only when no file in it
        is of a kind the rules single out. Rulegate's own and git's folders (a name starting with a dot)
        never count."""
        if self.is_folder(dest, cwd):
            dest = os.path.join(dest, os.path.basename(source.rstrip("/")))
        src, src_full = relative(source, cwd, self.root)
        dst, dst_full = relative(dest, cwd, self.root)
        if not src_full or not dst_full or not os.path.lexists(src_full) or os.path.lexists(dst_full):
            return False
        if src.startswith("/") or dst.startswith("/") or src in ("", "."):
            return False
        if os.path.dirname(src.rstrip("/")) != os.path.dirname(dst.rstrip("/")):
            return False  # moved to another folder: where it went is another place, not a new name
        if any(part.startswith(".") for part in (src + "/" + dst).split("/")):
            return False
        if os.path.islink(src_full) or (os.path.isfile(src_full) and os.stat(src_full).st_nlink > 1):
            return False
        if gate.scope_of(self.db, src) != gate.scope_of(self.db, dst):
            return False
        if os.path.isdir(src_full):
            return not self.resource_kinds(src, src_full)[0] and not matching(dst, self.resources)
        return matching(src, self.resources) == matching(dst, self.resources)

    def names_nothing(self, kind: str, arg: str, path: str, cwd: str, force: bool = False) -> bool:
        """True when a word acts on nothing at all, so it is no action.

        A pattern no file matches is passed on as it is written (`rm -f *.log` with no log file): it
        names no file, as long as no earlier command of this call may have made one: one that changed
        files (other than reading them) or that could not be read. So does a plain path that is not there
        given to `rm -f` (`rm -f .coverage`), on the same terms; without -f it is still read as named.
        """
        _, full = relative(path, cwd, self.root)
        if not full or os.path.lexists(full) or self.made_in_call(full) or self.unknown_cwd:
            return False  # (in a folder not worked out, what is there is not known)
        # rm -f of a path typed in the command, inside the repository, in a folder that is there: on a tool call
        # of a session (not words read for their kinds, in an empty folder), and only so many (a long loop asks).
        typed = (force and self.session and arg in self.typed and not any(ch in arg for ch in "$`")
                 and full.startswith(self.root + os.sep) and os.path.isdir(os.path.dirname(full))
                 and self.acted + self.skipped < ACTION_LIMIT)
        if not (any(ch in arg for ch in "*?[") and path == arg) and not typed:
            return False
        self.skipped += 1 if typed else 0
        if kind.split(".")[0] != "delete":
            return True
        read = self.kind_for_tool("Read")
        return not any(a.kind != read and a.part != self.part for a in self.actions)

    def is_folder(self, arg: str, cwd: str) -> bool:
        if any(ch in arg for ch in "$`*?["):
            return False
        _, full = relative(arg, cwd, self.root)
        return bool(full) and os.path.isdir(full)

    def variable_words(self, arg: str, cwd: str) -> list[str]:
        """An argument with its variables filled in, where every one is known; otherwise kept as it is.

        `$f` from `for f in a b` gives a and b; `"$PWD/src/x"` gives the path in the working folder;
        `$1` inside `bash -c '...' _ x` gives x.
        """
        found = list(VARIABLE.finditer(arg))
        if not found:
            return [arg]
        values = {}
        for match in found:
            name = match.group(1) or match.group(2)
            value = self.variables.get(name) if name in self.variables else (
                [cwd] if name == "PWD" else [os.path.expanduser("~")] if name == "HOME" else None)
            if not value:
                return [arg]
            values[name] = value
        if len(found) == 1 and found[0].group(0) == arg:
            return values[found[0].group(1) or found[0].group(2)]
        if any(len(value) != 1 for value in values.values()):
            return [arg]
        # A pattern is matched once the variable is filled in: `$HOME/.config/agent/*` names the files there.
        return expand(VARIABLE.sub(lambda m: values[m.group(1) or m.group(2)][0], arg), cwd)

    # Commands that only pass on some of the lines they are given (a pipeline after a listing of files).
    LINE_FILTERS = {"head", "tail", "sort", "uniq", "tac", "shuf", "grep", "egrep", "fgrep", "cat"}
    # find options that do something to the files rather than list them.
    FIND_ACTIONS = {"-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprint0", "-fprintf", "-fls"}

    # git ls-files options that choose which files it names, and leave each name on a line of its own.
    LS_FILES_PLAIN = {"-z", "-c", "--cached", "-o", "--others", "--exclude-standard", "-m", "--modified", "-d", "--deleted"}

    def listing(self, stages: list[list[str]], cwd: str) -> list[str] | None:
        """The files a pipeline that only lists files prints (`find DIR ...`, `ls DIR/*.txt | tail -n +2`,
        `git ls-files --others DIR`): every file it may print, read from the disk. None when the pipeline
        does anything else, or lists more than can be checked one by one."""
        stages = [strip_wrappers(list(stage)) for stage in stages]
        while len(stages) > 1 and stages[-1]:
            program, rest = os.path.basename(stages[-1][0]), stages[-1][1:]
            if program not in self.LINE_FILTERS:
                return None
            if program == "cat" and any(not t.startswith("-") for t in rest):
                return None  # cat FILE prints that file, not the lines it is given
            if program in ("grep", "egrep", "fgrep") and any(
                    t in ("-c", "--count", "-o", "--only-matching", "-l", "-L", "-r", "-R") for t in rest):
                return None
            stages.pop()
        if len(stages) != 1 or not stages[0]:
            return None
        tokens = stages[0]
        program = os.path.basename(tokens[0])
        if any("$" in t or "`" in t for t in tokens):
            return None
        if program == "find":
            if any(t in self.FIND_ACTIONS for t in tokens[1:]):
                return None
            found = find_files(tokens, cwd, self)
            return None if found is None else [relative(f, cwd, cwd)[0] if os.path.isabs(f) else f for f in found]
        if program == "ls":
            flags = "".join(t[1:] for t in tokens[1:] if t.startswith("-") and not t.startswith("--"))
            if "R" in flags or "--recursive" in tokens:
                return None
            hidden = "a" in flags or "A" in flags
            out = []
            for word in [t for t in tokens[1:] if not t.startswith("-")] or ["."]:
                for path in expand(word, cwd):
                    full = os.path.join(cwd, os.path.expanduser(path))
                    rel = os.path.relpath(full, cwd) if os.path.isabs(path) else path
                    if os.path.isdir(full) and "d" not in flags:
                        # ls DIR prints the names in it, without the folder (xargs -I{} rm DIR/{} adds it back).
                        try:
                            names = sorted(os.listdir(full))
                        except OSError:
                            return None
                        out += [n for n in names if hidden or not n.startswith(".")]
                    elif os.path.lexists(full):
                        out.append(rel)
                    if len(out) > LISTED_FILES:
                        return None
            return out
        if program == "git" and git_sub(tokens) == "ls-files":
            words = tokens[tokens.index("ls-files") + 1:]
            options = {w for w in (words[:words.index("--")] if "--" in words else words) if w.startswith("-")}
            if options <= self.LS_FILES_PLAIN and tokens[1] == "ls-files":
                # git says which files it prints: without -o only those it tracks (not .env), and '*.csv' at any depth.
                listed = self.git(cwd, "ls-files", "-z", *words)
                if isinstance(listed, str):
                    out = list(dict.fromkeys(p for p in listed.split("\0") if p))
                    return out if len(out) <= LISTED_FILES else None
            paths, at = [], 0
            while at < len(words):
                word = words[at]
                if word in ("-x", "--exclude", "-X", "--exclude-from", "--format", "--with-tree"):
                    at += 2
                    continue
                if not word.startswith("-"):
                    paths.append(word)
                at += 1
            out = []
            for folder in paths or ["."]:
                for path in expand(folder, cwd):
                    full = os.path.normpath(os.path.join(cwd, path))
                    if os.path.isfile(full):
                        out.append(os.path.relpath(full, cwd))
                        continue
                    for dirpath, dirnames, filenames in os.walk(full):
                        dirnames[:] = [d for d in dirnames if d != ".git"]
                        if not self.spend(len(filenames) + len(dirnames)):
                            return None
                        out += [os.path.relpath(os.path.join(dirpath, n), cwd) for n in filenames]
                        if len(out) > LISTED_FILES:
                            return None
            return out
        return None

    def listing_substitutions(self, command: str, cwd: str) -> str:
        """Put the files in place of a command substitution that only lists files (`rm -f $(find scratch -name
        '*.log')`), so the command is read for those files. Any other substitution is left as it is."""
        if "$(" not in command:
            return command
        out, at, quote = [], 0, None
        while at < len(command):
            ch = command[at]
            if quote == "'":
                quote = None if ch == "'" else quote
            elif ch == "'" and quote is None:
                quote = "'"
            elif ch == '"':
                quote = None if quote == '"' else '"'
            elif ch == "\\":
                out.append(command[at:at + 2])
                at += 2
                continue
            elif quote is None and command.startswith("$(", at) and not command.startswith("$((", at):
                end = closing_bracket(command, at + 2)
                files = None
                if end is not None:
                    try:
                        parts = list(split_commands(command[at + 2:end]))
                    except ValueError:
                        parts = []
                    if parts and all(sep in ("|", None) for _, sep in parts[:-1]) and parts[-1][1] is None \
                            and all(sep == "|" for _, sep in parts[:-1]):
                        files = self.listing([tokens for tokens, _ in parts], cwd)
                if files is not None:
                    out.append(" ".join(shlex.quote(f) for f in files))
                    at = end + 1
                    continue
            out.append(ch)
            at += 1
        return "".join(out)

    def find_files(self, tokens: list[str], cwd: str) -> list[str] | None:
        files = find_files(tokens, cwd, self)
        if files is None:
            self.add_unknown(self.shown(" ".join(tokens)), "find would look at too many files to check one by one; "
                             "ask before running it")
        return files

    def spend(self, entries: int = 1) -> bool:
        """Count entries looked at on disk; False once the call has looked at too many."""
        self.work -= entries
        return self.work >= 0

    def find(self, tokens: list[str], cwd: str, depth: int = 0) -> None:
        files = self.find_files(tokens, cwd)
        if files is None:
            return
        rest = tokens[1:]
        runs = [i for i, t in enumerate(rest) if t in FIND_RUNS]
        for at in runs:
            inner = []
            for token in rest[at + 1:]:
                if token in {";", "+", "\\;"}:
                    break
                inner.append(token)
            if self.runs_with_inputs(inner, files, "{}", cwd, depth):
                continue
            self.command(strip_wrappers([t for t in inner if t != "{}"]), cwd, files=files)
        for kind, _, _ in self.match(tokens):
            for path in files:
                self.add(kind["id"], path, cwd, " ".join(tokens))

    def fd(self, tokens: list[str], cwd: str, depth: int = 0) -> None:
        """`fd PATTERN [PATH] -x CMD` / `-X CMD` runs CMD on the files it finds, as find -exec does."""
        runs = fd_parts(tokens)[4]
        if not runs:
            return  # it only lists files
        files = fd_files(tokens, cwd, self)
        if files is None:
            self.add_unknown(self.shown(" ".join(tokens)), "fd would look at too many files to check one by one; "
                             "ask before running it")
            return
        for inner in runs:
            if not inner:
                continue
            marks = ("{}", "{/}", "{//}", "{.}", "{/.}")
            inner = [("{}" if t in marks else t) for t in inner]
            if self.runs_with_inputs(inner, files, "{}", cwd, depth):
                continue
            self.command(strip_wrappers([t for t in inner if t != "{}"]), cwd, files=files)

    def listed_program(self, tokens: list[str]) -> bool:
        """True when a vocabulary pattern names these leading words but its flags or operands leave this
        use out (pip install -e ., open .): a command the vocabulary knows, not an unknown program."""
        return any(argv_matches(tokens, pattern["argv"]) for kind in self.kinds for pattern in kind["commands"])

    def match(self, tokens: list[str]) -> list[tuple[dict, int, dict]]:
        """The most specific patterns that match: longest argv, then a flag match.

        One command can perform more than one kind of action (cp reads its
        sources and writes its destination), so every kind tied at the best
        score is returned, as (kind, words used, pattern).
        """
        found = []
        for kind in self.kinds:
            for pattern in kind["commands"]:
                argv = pattern["argv"]
                if not argv_matches(tokens, argv):
                    continue
                flags = pattern.get("flags_any")
                if flags and not any(has_flag(tokens[len(argv):], f) for f in flags):
                    continue
                if any(has_flag(tokens[len(argv):], f) for f in pattern.get("flags_none", [])):
                    continue  # git rm --cached keeps the file on disk
                if pattern.get("operands") == "some" and not operands(tokens[len(argv):]):
                    continue  # npm install with no package installs what package.json declares
                found.append(((len(argv), 1 if flags else 0), kind, len(argv), pattern))
        if not found:
            return []
        best = max(score for score, _, _, _ in found)
        seen, out = set(), []
        for score, kind, used, pattern in found:
            if score == best and kind["id"] not in seen:
                seen.add(kind["id"])
                out.append((kind, used, pattern))
        return out
