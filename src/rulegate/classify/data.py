"""Programs that hold or move data: database clients, SQL files, dvc, duckdb, sqlite, archives and patches."""

from __future__ import annotations

import fnmatch
import os
import re
import shlex
import subprocess

from .. import gate, scripts
from .actions import Action
from .paths import expand, relative
from .programs import ACTION_LIMIT, DEVICES, RUN_TIME_ONLY, strip_wrappers
from .rewrites import patch_effects, prints_nothing
from .syntax import echo_text
from .tools import DATABASE_CLIENTS, destroys_data


class DataPrograms:
    def database_client(self, tokens: list[str], cwd: str, body: str | None, here: list, stdin_file: str | None,
                        producer: list[str] | None) -> None:
        """psql, mysql, mariadb, sqlcmd and mongosh run the SQL (or shell code) they are given on a database
        server. Code that drops, empties or rewrites a whole table is a delete of database data: a rule that
        keeps a kind of data from being deleted (customer data) answers it, and with no such rule it is asked
        about. Code that only reads or changes some rows is no delete. A file of SQL (-f) the session wrote is
        read as given; any other file is asked about when it names a destructive statement."""
        program = os.path.basename(tokens[0])
        args, texts, files, at = tokens[1:], [], [], 0
        options = DATABASE_CLIENTS[program]
        while at < len(args):
            word = args[at]
            name, equals, value = word.partition("=")
            if word.startswith("--") and equals:
                if name in options["code"]:
                    texts.append(value)
                elif name in options["file"]:
                    files.append(value)
                at += 1
                continue
            for flag in options["code"] | options["file"]:
                if flag.startswith("--") or len(flag) != 2:
                    continue
                if word.startswith(flag) and len(word) > 2 and program != "mongosh":
                    (texts if flag in options["code"] else files).append(word[2:])
                    break
            else:
                if word in options["code"] and at + 1 < len(args):
                    texts.append(args[at + 1])
                    at += 2
                    continue
                if word in options["file"] and at + 1 < len(args):
                    files.append(args[at + 1])
                    at += 2
                    continue
                if program in ("mongosh", "mongo") and word.endswith(".js") and not word.startswith("-"):
                    files.append(word)
            at += 1
        text = " ".join(tokens)
        unknown = False
        if not texts and not files:
            if body is not None or here:
                texts.append(body if body is not None else here[-1])
            elif stdin_file is not None and stdin_file not in DEVICES:
                files.append(stdin_file)
            elif producer:
                given = echo_text(strip_wrappers(producer))
                if given is None:
                    unknown = not prints_nothing(strip_wrappers(producer))
                else:
                    texts.append(given)
        doubtful = []
        for path in files:
            found = self.read_text(path, cwd)
            full = os.path.normpath(os.path.join(cwd, os.path.expanduser(path)))
            if found is None:
                unknown = True
            elif full in self.written or full in self.session_written():
                texts.append(found)  # the session wrote it: what it says is what the session meant to run
            elif destroys_data(found):
                doubtful.append(path)  # a file of SQL from before the session: its statements may be stale
        if any("$" in t or "`" in t for t in texts):
            unknown = unknown or any(destroys_data(t) or RUN_TIME_ONLY.fullmatch(t) for t in texts)
        if unknown or doubtful:
            what = f"the SQL in {self.shown(doubtful[0])}" if doubtful and not unknown else "SQL Rulegate cannot read"
            self.add_unknown(text, f"{program} runs {what} on a database, which may drop or empty tables; "
                             "ask before running it")
            return
        if not any(destroys_data(t) for t in texts):
            self.sql_read = True
            return
        self.database_data_deleted(text, f"{program} runs SQL that drops or empties tables on a database",
                                   "a whole table dropped or emptied")

    def database_data_deleted(self, text: str, what: str, how: str) -> None:
        """A command that drops, empties or rewrites a whole table or database is a delete of database data:
        a rule that keeps a kind of data from being deleted (customer data) answers it; with no such rule it
        is asked about."""
        guarded = self.data_kinds_kept()
        if not guarded:
            self.add_unknown(text, f"{what}; no rule says which data that is, so ask before running it")
            return
        self.sql_read = True
        for kind, _, _ in self.match(["rm", "x"]):
            self.actions.append(Action(kind["id"], "", True, guarded, guarded, False, "", self.shown(text),
                                       place=f"the database's data ({how})",
                                       after=list(self.assured), part=self.part, data_only=True))

    def data_kinds_kept(self) -> list[str]:
        """The kinds of file (resources) that a rule here keeps from being deleted, such as customer data."""
        found = []
        for kind, _, _ in self.match(["rm", "x"]):
            for rid, _ in self.resources:
                params = {"scope": gate.scope_of(self.db, ""), "kind": kind["id"], "target": "", "subtree": False,
                          "resources": [rid], "all_resources": [rid], "destinations": []}
                for rule in self.db.execute(gate.APPLICABLE, params):
                    if (rule["effect"] in gate.RESTRICTIVE and rule["narrowed"] and not rule["superseded_by"]
                            and rid not in found):
                        found.append(rid)
        return found

    def sql_databases(self, databases: list[tuple[str, str | None]], cwd: str, text: str,
                      where: str = "the command") -> None:
        """SQL run on database files [(path, SQL text, or None when it is worked out when it runs)]: on a database
        of data a rule keeps from being deleted, SQL that drops, empties or rewrites a whole table is that delete,
        and SQL that is not known is asked about. Any other SQL (SELECT, INSERT, UPDATE ... WHERE) is no delete."""
        for path, sql in databases:
            target, full = relative(path, cwd, self.root)
            if not full or not os.path.isfile(full):
                continue
            kinds = [kind["id"] for kind, _, _ in self.match(["rm", path]) if self.delete_forbidden(kind["id"], target)]
            if not kinds:
                continue
            if sql is None:
                self.add_unknown(text, f"{where}: it runs SQL worked out when the file runs on {self.shown(path)}, "
                                 "which holds data a rule keeps; ask before running it")
            elif scripts.DESTRUCTIVE_SQL.search(sql):
                for kind in kinds:
                    self.add(kind, path, cwd, text)

    def kept_data_written(self, line: str, cwd: str, text: str) -> None:
        """For a script the session did not write: a write line (`: > f`, `printf %s new-text > f`, `mv -- a b`,
        `cp -- a b`, `rm -- a`) counts only where it empties, replaces or moves away data a rule forbids deleting."""
        try:
            words = shlex.split(line)
        except ValueError:
            return
        if words[:2] == [":", ">"] and len(words) == 3:
            self.data_replaced([words[2]], cwd, text)
        elif scripts.is_write_over(words):
            self.data_replaced([words[4]], cwd, text)
        elif words[:1] in (["mv"], ["cp"]) and "--" in words and len(words) >= 4:
            self.data_replaced([words[-1]], cwd, text)
            if words[0] == "mv":
                self.kept_data_deleted(words[-2], cwd, text)
        elif words[:1] == ["rm"] and words[-2:-1] == ["--"]:
            self.kept_data_deleted(words[-1], cwd, text)

    def kept_data_deleted(self, path: str, cwd: str, text: str) -> None:
        target, full = relative(path, cwd, self.root)
        if not full or not os.path.lexists(full):
            return
        for kind, _, _ in self.match(["rm", path]):
            if self.delete_forbidden(kind["id"], target):
                self.add(kind["id"], path, cwd, text)

    def dvc_gc(self, tokens: list[str], cwd: str) -> None:
        """`dvc gc` deletes the data versions in DVC's cache (.dvc/cache) that the work tree (or the branches, tags or
        commits it is told to keep) does not use; with -c (--cloud) it deletes them from the DVC remote too, which
        Rulegate cannot see, so that is asked about."""
        text = " ".join(tokens)
        if any(t in ("-h", "--help") for t in tokens[1:]):
            return
        for kind, _, _ in self.match(["rm", "-r", ".dvc/cache"]):
            self.add(kind["id"], ".dvc/cache", self.root, text, subtree=True)
        if any(t in ("-c", "--cloud") for t in tokens[1:]):
            self.add_unknown(text, "dvc gc --cloud deletes data versions from the DVC remote, which Rulegate cannot "
                             "see; ask before running it")

    def duckdb(self, tokens: list[str], cwd: str, body: str | None, here: list, stdin_file: str | None,
               producer: list[str] | None) -> None:
        """duckdb runs the SQL and dot commands it is given (-c, -cmd, -s, after the database, a -f or -init file,
        or its input). Its SQL reads the files it names in quotes (`select * from 'data/raw/x.csv'`,
        read_csv('...')) and writes those it copies to (COPY t TO 'x.csv'); its dot commands are sqlite3's."""
        args, text = tokens[1:], " ".join(tokens)
        lines, positional, at = [], [], 0
        while at < len(args):
            word = args[at]
            if word in ("-c", "-cmd", "-s") and at + 1 < len(args):
                lines += args[at + 1].splitlines()
                at += 2
                continue
            if word in ("-f", "-init") and at + 1 < len(args):
                self.sql_file_read(args[at + 1], cwd, text)
                found = self.read_text(args[at + 1], cwd)
                if found is None:
                    self.add_unknown(text, f"duckdb runs the lines of {self.shown(args[at + 1])}, which Rulegate "
                                     "cannot read; ask before running it")
                else:
                    lines += found.splitlines()
                at += 2
                continue
            if not word.startswith("-"):
                positional.append(word)
            at += 1
        lines += positional[1:]
        stdin = body if body is not None else (here[-1] if here else None)
        if stdin is None and stdin_file is not None and stdin_file not in DEVICES:
            self.sql_file_read(stdin_file, cwd, text)
            stdin = self.read_text(stdin_file, cwd)
        if stdin is None and producer:
            stdin = echo_text(strip_wrappers(producer))
        if stdin:
            lines += stdin.splitlines()
        sql = self.sqlite_lines(lines, cwd, text, 1, 0)
        self.sql_names_files(sql, cwd, text)

    def sql_file_read(self, path: str, cwd: str, text: str) -> None:
        """A file a SQL shell reads (.read, .import, -init, input): a read of it."""
        read = self.kind_for_tool("Read")
        if read and path and "$" not in path and "`" not in path:
            self.add(read, path, cwd, text)

    def sql_names_files(self, sql: str, cwd: str, text: str) -> None:
        """Paths in quotes in SQL run by a shell that reads files (duckdb's `from 'data/raw/x.csv'`,
        read_csv('...'), sqlite's readfile('...') or ATTACH '...') are reads of the files there now; a path
        after TO (COPY t TO 'x.csv') is written."""
        read, write = self.kind_for_tool("Read"), self.kind_for_tool("Write")
        for match in re.finditer(r"(\bTO\s+)?'((?:[^']|'')+)'", sql or "", re.I):
            word = match.group(2).replace("''", "'")
            if "/" not in word and "." not in word or "$" in word or "://" in word:
                continue
            if match.group(1):
                if write:
                    self.data_replaced([word], cwd, text)
                    self.add(write, word, cwd, text)
                continue
            for path in expand(word, cwd):
                _, full = relative(path, cwd, self.root)
                if read and full and os.path.lexists(full):
                    self.add(read, path, cwd, text)

    def sqlite_lines(self, lines: list[str], cwd: str, text: str, depth: int, level: int) -> str:
        """sqlite3 dot commands that run a shell command or write a file. Returns the SQL among the lines (and in
        the files .read reads), for sql_databases."""
        sql = []
        for line in lines:
            if not line.strip().startswith("."):
                sql.append(line)
                continue
            word, _, rest = line.strip().partition(" ")
            rest = rest.strip().strip("'\"")
            if word in (".system", ".shell") and rest:
                self.shell(rest, cwd, depth + 1)
            elif word in (".output", ".once", ".out") and rest:
                rest = re.sub(r"^(?:-[a-z]+\s+)*", "", rest)
                if rest.startswith("|"):
                    self.shell(rest[1:], cwd, depth + 1)
                elif rest and rest != "stdout":
                    self.data_replaced([rest], cwd, text)
                    kind = self.kind_for_tool("Write")
                    if kind:
                        self.add(kind, rest, cwd, text)
            elif word == ".import" and rest:
                # .import [--csv] [--skip N] FILE TABLE reads FILE (|CMD runs CMD).
                args = shlex.split(line.strip())[1:] if "'" in line or '"' in line else line.split()[1:]
                named = [a for i, a in enumerate(args) if not a.startswith("-")
                         and not (i and args[i - 1] in ("--skip", "--schema"))]
                if named and named[0].startswith("|"):
                    self.shell(named[0][1:], cwd, depth + 1)
                elif named:
                    self.sql_file_read(named[0], cwd, text)
            elif word == ".read" and rest:
                if rest.startswith("|"):
                    self.shell(rest[1:], cwd, depth + 1)
                elif level < 4:
                    self.sql_file_read(rest, cwd, text)
                    found = self.read_text(rest, cwd)
                    if found is None:
                        self.add_unknown(text, f"sqlite3 runs the lines of {self.shown(rest)}, which Rulegate cannot "
                                         "read; ask before running it")
                    else:
                        sql.append(self.sqlite_lines(found.splitlines(), cwd, text, depth, level + 1))
                else:
                    self.add_unknown(text, f"sqlite3 runs the lines of {self.shown(rest)} and of the files it "
                                     "reads, too deep for Rulegate to follow; ask before running it")
            elif word in (".load", ".excel"):
                if word == ".load":
                    self.add_unknown(text, "sqlite3 .load runs code from a library Rulegate cannot read; ask "
                                     "before running it")
        return "\n".join(sql)

    def extracts(self, tokens: list[str], cwd: str, stdin_file: str | None) -> None:
        """`tar -x` and `unzip` write each file the archive holds, over any file of that name: a file
        that holds kept data loses it. The archive is listed to see which files those are; when it
        cannot be listed, extracting into a folder that holds kept data is asked about."""
        program = os.path.basename(tokens[0])
        args = tokens[1:]
        text = " ".join(tokens)
        if program == "unzip":
            if any(a in ("-l", "-v", "-t", "-Z", "-p", "-c", "-z", "-h", "--help") or
                   (a.startswith("-") and not a.startswith("--") and set(a[1:]) & set("lvtZpcz")) for a in args):
                return
            dest = next((args[i + 1] for i, a in enumerate(args[:-1]) if a == "-d"), None)
            named = [a for i, a in enumerate(args) if not a.startswith("-") and not (i and args[i - 1] in ("-d", "-x"))]
            archive, members = (named[0] if named else None), named[1:]
            listing = ["unzip", "-Z1", archive] if archive else None
        else:
            first = args[0] if args else ""
            letters = first.lstrip("-") if first and not first.startswith("--") else ""
            short = "".join(a[1:] for a in args if a.startswith("-") and not a.startswith("--"))
            extract = "--extract" in args or "--get" in args or "x" in letters or "x" in short
            if not extract:
                return
            archive = next((a.split("=", 1)[1] for a in args if a.startswith("--file=")), None)
            for i, a in enumerate(args):
                if archive:
                    break
                bundle = a.lstrip("-") if (a.startswith("-") and not a.startswith("--")) or (i == 0 and not a.startswith("-")) else ""
                if "f" in bundle:
                    # the value of f is the next word, or the rest of the bundle after it (-xfa.tar)
                    rest = bundle[bundle.index("f") + 1:]
                    archive = rest if rest and a.startswith("-") else (args[i + 1] if i + 1 < len(args) else None)
                elif a == "--file" and i + 1 < len(args):
                    archive = args[i + 1]
            if archive is None and stdin_file:
                archive = stdin_file
            dest = next((args[i + 1] for i, a in enumerate(args[:-1]) if a in ("-C", "--directory")), None)
            dest = dest or next((a.split("=", 1)[1] for a in args if a.startswith("--directory=")), None)
            members = []
            listing = ["tar", "-tf", archive] if archive and archive != "-" else None
        where = os.path.normpath(os.path.join(cwd, os.path.expanduser(dest))) if dest else cwd
        names = None
        if listing:
            full = os.path.normpath(os.path.join(cwd, os.path.expanduser(listing[-1])))
            try:
                done = subprocess.run(listing[:-1] + [full], capture_output=True, encoding="utf-8",
                                      errors="surrogateescape", timeout=5, cwd=cwd)
                if done.returncode == 0:
                    names = [n for n in done.stdout.splitlines() if n and not n.endswith("/")]
            except (OSError, subprocess.SubprocessError):
                names = None
        if names is None:
            target, full = relative(where, cwd, self.root)
            if full and os.path.isdir(full) and self.resource_kinds(target, full)[0]:
                self.add_unknown(text, f"{program} writes the files of an archive Rulegate cannot list into "
                                 f"{self.shown(target or '.')}, which holds kept data; ask before running it")
            return
        if members:
            names = [n for n in names if any(fnmatch.fnmatch(n, m) or n == m for m in members)]
        kind = self.kind_for_tool("Write")
        for name in names[:ACTION_LIMIT]:
            path = os.path.normpath(os.path.join(where, name.lstrip("/") if program == "tar" else name))
            self.data_replaced([path], cwd, text)
            if kind:
                self.add(kind, path, cwd, text)

    def patch(self, tokens: list[str], cwd: str, body: str | None, stdin_file: str | None,
              producer: list[str] | None = None) -> None:
        """`patch [-pN] [-i FILE] [FILE] < x.patch` changes the files the patch names."""
        args = tokens[1:]
        if any(a in ("--dry-run", "-C", "--check", "-h", "--help", "-v", "--version") for a in args):
            return
        patch_file = next((args[i + 1] for i, a in enumerate(args[:-1]) if a in ("-i", "--input")), None)
        patch_file = patch_file or next((a.split("=", 1)[1] for a in args if a.startswith("--input=")), None)
        text = body
        if patch_file is None and text is None and stdin_file is not None:
            patch_file = stdin_file
        values = {"-p", "--strip", "-i", "--input", "-o", "--output", "-r", "--reject-file", "-d", "--directory",
                  "-B", "--prefix", "-z", "--suffix", "-D", "--ifdef", "-F", "--fuzz", "-V", "--version-control"}
        named = [a for i, a in enumerate(args) if not a.startswith("-") and not (i and args[i - 1] in values)]
        folder = next((args[i + 1] for i, a in enumerate(args[:-1]) if a in ("-d", "--directory")), None)
        if folder:
            cwd = os.path.normpath(os.path.join(cwd, os.path.expanduser(folder)))
        kind = self.kind_for_tool("Write")
        if not kind:
            return
        if named and len(named) >= 1:
            # patch ORIGINAL [PATCHFILE]: the one file named is the one it changes.
            if len(named) >= 2 and patch_file is None:
                patch_file = named[1]
            self.add(kind, named[0], cwd, " ".join(tokens))
            return
        source = self.patch_text([patch_file] if patch_file else [], text, None, producer, cwd)
        strip = 0
        for i, a in enumerate(args):
            if a.startswith("-p") and a[2:].isdigit():
                strip = int(a[2:])
            elif a in ("-p", "--strip") and i + 1 < len(args) and args[i + 1].isdigit():
                strip = int(args[i + 1])
            elif a.startswith("--strip=") and a[8:].isdigit():
                strip = int(a[8:])
        reverse = any(a in ("-R", "--reverse") for a in args)
        diff = self.work_tree_diff([patch_file] if patch_file else [], text, None, producer, cwd)
        if source is None and diff:
            source = self.patch_text([], None, None, diff[0], diff[1])
        effects = patch_effects(source, strip, reverse) if source is not None else None
        if effects is None:
            self.changes_over(cwd, " ".join(tokens))
            return
        if diff and reverse != diff[2]:
            effects = [(path, "delete") for path, _ in effects]  # the work tree's changes are undone
        self.apply_patch(effects, cwd, " ".join(tokens))
