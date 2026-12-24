"""Scripts and code a command runs: files, standard input, generated code, imports and .env readers."""

from __future__ import annotations

import json
import os
import re
import shlex
from collections.abc import Callable
from typing import TYPE_CHECKING

from .. import gate, queries, scripts
from .code import CODE_READERS, DELETE_CALL, READ_ONLY_READERS, WRITE_CALL, vim_shell_commands
from .paths import LISTED_FILES, WALK_LIMIT, expand, globs_overlap, matching, relative, venv_folder
from .programs import (
    DEVICES, INTERPRETERS, OUTPUT_REDIRECTS, RUN_TIME_ONLY, SAME_AS, SHELLS, UNKNOWN_INPUT, strip_wrappers,
)
from .rewrites import prints_nothing
from .syntax import echo_text
from .tools import DEPENDENCY_LIST, codegen_outputs

if TYPE_CHECKING:
    from ..scripts import Effects

# Ways an ex command runs code that is not read here.
VIM_CODE = re.compile(r"\b(?:system|systemlist|job_start|jobstart|libcall|termopen)\s*\(|^[\s:]*(?:py|python3?|pyx|"
                      r"lua|perl|ruby|tcl|mz|so|source|ter(?:minal)?|call|exe(?:cute)?|norm(?:al)?)\b")

# Options that load an env file into the program's environment (node, bun, deno, uv run, docker run, compose).
ENV_FILE_OPTIONS = {"--env-file", "--env-from-file", "--from-env-file", "--dotenv", "--dotenv-path", "--dotenv-filename"}

# Programs that write over the files they are given; xargs and find -exec read them once per file.
FILE_REWRITERS = {"sed", "awk", "gawk", "mawk", "nawk", "truncate", "tee", "sort", "cp", "mv", "dd", "install",
                  "ex", "vi", "vim", "nvim", "shred"}


class ScriptReader:
    # --- script files -------------------------------------------------------

    # Options that name a file the program writes its report or result to, for any program.
    OUTPUT_OPTIONS = ("--junitxml", "--junit-xml", "--output", "--output-file", "--outfile", "--out-file", "--html",
                      "--report-file", "--log-file", "--result-log", "--outDir", "--outFile", "--declarationDir")
    # Programs whose -o names the file they write (pytest's -o sets an option, so it is not here).
    DASH_O_WRITERS = {"gcc", "cc", "clang", "g++", "c++", "clang++", "rustc", "go", "pandoc", "nvcc", "ld", "as"}

    def tsc_outputs(self, tokens: list[str], cwd: str) -> list[str]:
        """The folders (or file) tsc writes its output to: --outDir, --outFile, --declarationDir, or the same
        settings in the tsconfig.json it builds (-p, --project, or the one in the working folder)."""
        args, found = tokens[1:], []
        if any(a in ("--noEmit", "--help", "-h", "--version", "-v", "--showConfig", "--init") for a in args):
            return []
        for at, word in enumerate(args):
            name, eq, value = word.partition("=")
            if name in ("--outDir", "--outFile", "--declarationDir"):
                found.append(value if eq else (args[at + 1] if at + 1 < len(args) else ""))
        if found:
            return [f for f in found if f and "$" not in f and "`" not in f]
        project = next((args[at + 1] for at, word in enumerate(args[:-1]) if word in ("-p", "--project")), ".")
        config = os.path.join(cwd, project)
        if os.path.isdir(config):
            config = os.path.join(config, "tsconfig.json")
        text = self.read_text(config, cwd) if os.path.isfile(config) else None
        if not text:
            return []
        try:
            options = json.loads(re.sub(r"(?m)^\s*//.*$|,(?=\s*[}\]])", "", text)).get("compilerOptions") or {}
        except (ValueError, AttributeError):
            return []
        base = os.path.dirname(os.path.relpath(config, cwd))
        return [os.path.join(base, options[key]) for key in ("outDir", "outFile", "declarationDir")
                if isinstance(options.get(key), str) and options[key]]

    def output_files(self, tokens: list[str], cwd: str) -> None:
        """A file a command writes its report or result to that is not there yet (pytest --junitxml=r.xml,
        gcc -o app) is a file the command creates: a later delete of it in the same call removes only
        what the call made."""
        kind = self.kind_for_tool("Write")
        if not kind or codegen_outputs(tokens) is not None:
            return  # a code generator's output is read in Classifier.simple
        program, args = os.path.basename(tokens[0]), tokens[1:]
        found = []
        for at, word in enumerate(args):
            name, equals, value = word.partition("=")
            if name in self.OUTPUT_OPTIONS and equals:
                found.append(value)
            elif word in self.OUTPUT_OPTIONS and at + 1 < len(args):
                found.append(args[at + 1])
            elif program in self.DASH_O_WRITERS and word == "-o" and at + 1 < len(args):
                found.append(args[at + 1])
        if program == "tee":
            if any(t in ("-a", "--append") for t in args):
                for path in [t for t in args if not t.startswith("-") and DEPENDENCY_LIST.search(t)]:
                    self.appends_dependency(path, cwd, " ".join(tokens))
            # pytest | tee test.log makes test.log (note_writes has already noted its text).
            for path in [t for t in args if not t.startswith("-") and not any(ch in t for ch in "$`*?")]:
                _, full = relative(path, cwd, self.root)
                if full and not path.startswith("/dev/") and not os.path.lexists(full):
                    self.add(kind, path, cwd, " ".join(tokens))
        venv = venv_folder(tokens)
        if venv:
            found.append(venv)  # python3 -m venv venv makes the folder venv
        if program == "tsc":
            # tsc writes the JavaScript it builds into its outDir (named, or set in the tsconfig.json -p names): a
            # write of that folder, which a rule on it still meets. Without one it writes beside each source file.
            for folder in self.tsc_outputs(tokens, cwd):
                self.add(kind, folder, cwd, " ".join(tokens))
        for path in found:
            if not path or path == "-" or path.startswith("/dev/") or any(ch in path for ch in "$`*?"):
                continue
            _, full = relative(path, cwd, self.root)
            if full and not os.path.lexists(full) and full not in self.written:
                self.add(kind, path, cwd, " ".join(tokens))
                self.written[full] = None

    def note_writes(self, tokens: list[str], redirects: list[tuple[str, str]], cwd: str, body: str | None) -> None:
        """Remember what this command writes, so a script it writes can be read when a later command runs it."""
        program = os.path.basename(tokens[0]) if tokens else ""
        text = body if body is not None and program in ("cat", "tee") else echo_text(tokens)
        paths = [path for op, path in redirects if op in OUTPUT_REDIRECTS]
        if program == "tee":
            paths += [t for t in tokens[1:] if not t.startswith("-")]
        for path in paths:
            if path.startswith("/dev/"):
                continue
            full = os.path.normpath(os.path.join(cwd, os.path.expanduser(path)))
            self.written[full] = text if text is not None and full not in self.written else None

    def runs_with_inputs(self, inner: list[str], files: list[str] | None, replace: str | None, cwd: str,
                         depth: int) -> bool:
        """A shell or interpreter that xargs or find -exec runs is read once for each file it is given,
        with the file where it goes: in place of the replace string ({}), or after the command. When the
        files are not known, an unknown word takes their place, so a delete of it asks. A program no kind
        lists (gzip, base64) is read with the files it is given named. Returns False for any other program."""
        inner = strip_wrappers(inner)
        if not inner:
            return False
        rewriter = SAME_AS.get(os.path.basename(inner[0]), os.path.basename(inner[0])) in FILE_REWRITERS
        if os.path.basename(inner[0]) not in SHELLS and scripts.program_name(inner[0]) not in INTERPRETERS:
            # A program that writes over the files it is given (sed -i, truncate, tee, cp) is read once per
            # file, as it is when the file is named, so a rewrite of kept data is its delete there too.
            joined = bool(replace) and any(replace in t and t != replace for t in inner)  # {}.bak, f=@{}
            if files is None or (not rewriter and not joined and self.match(inner + ["file"])):
                return False
            if not rewriter and not joined:
                # A program no kind lists (gzip, base64, curl -F f=@{}) is read as it is when the files are named.
                if not replace or not any(replace in t for t in inner):
                    if files:
                        self.simple(inner + files, cwd, None, depth + 1)
                    return True
                at = inner.index(replace)
                if files:
                    self.simple(inner[:at] + files + [t for t in inner[at:] if t != replace], cwd, None, depth + 1)
                return True
            if len(files) > 200:
                return False
        words = files if files is not None and len(files) <= 200 else [UNKNOWN_INPUT]
        for word in words or [UNKNOWN_INPUT]:
            if replace and any(replace in t for t in inner):
                self.simple([t.replace(replace, word) for t in inner], cwd, None, depth + 1)
            else:
                self.simple(inner + [word], cwd, None, depth + 1)
        return True

    def runs_stdin(self, tokens: list[str], language: str, text: str | None, path: str | None, args: list[str],
                   cwd: str, depth: int, live: bool = False) -> bool:
        """Read what a shell or interpreter runs from standard input: `text` (a here-document or
        here-string) or the file `path`. Returns False when nothing is given on standard input here.
        `live` says the text still holds a variable or a command's output the shell fills in."""
        if text is not None:
            if RUN_TIME_ONLY.fullmatch(text) or (live and language != "shell"):
                self.add_unknown(" ".join(tokens), f"{os.path.basename(tokens[0])} runs what a variable or another "
                                 "command holds, which is only known when it runs; ask before running it")
            elif language == "shell":
                text, functions = scripts.shell_text(text)
                self.functions.update(functions)
                self.with_arguments([tokens[0]] + list(args), lambda: self.shell(text, cwd, depth + 1))
            elif language in scripts.READERS:
                self.read_code(language, text, args, tokens, "the code it is given", cwd, depth)
                self.stdin_code_reads(language, text, args, tokens, cwd)
            else:
                self.add_unknown(" ".join(tokens), f"{os.path.basename(tokens[0])} runs the code it is given, which "
                                 "Rulegate cannot read; ask before running it")
            return True
        if path is None:
            return False
        if language == "shell":
            read = self.script([path] + list(args), cwd, depth, True)
        else:
            read = self.script([tokens[0], path] + list(args), cwd, depth, False)
        if not read:
            self.add_unknown(" ".join(tokens), f"{os.path.basename(tokens[0])} runs what it reads from {path}, "
                             "which Rulegate cannot read; ask before running it")
        return True

    def key_tool_files(self, tokens: list[str], cwd: str) -> None:
        """openssl and ssh-keygen write the keys and certificates they make to the files they are given
        (`openssl genrsa -out server.key`, `openssl req -keyout x.key -out x.csr`, `ssh-keygen -f deploy.pem`),
        whether or not a file is there: a write of each, as a Write of that path is. The files they read keys
        from (`openssl rsa -in x.key`, `ssh-keygen -y -f x.pem`, which prints the public half) are reads."""
        program = os.path.basename(tokens[0])
        if program not in ("openssl", "ssh-keygen"):
            return
        read, write = self.kind_for_tool("Read"), self.kind_for_tool("Write")
        args, text = tokens[1:], " ".join(tokens)
        reads, writes = [], []
        for at, word in enumerate(args):
            value = args[at + 1] if at + 1 < len(args) else None
            if value is None or "$" in value or "`" in value:
                continue
            if program == "openssl":
                if word in ("-out", "-keyout"):
                    writes.append(value)
                elif word in ("-in", "-key", "-inkey", "-signkey", "-CAkey"):
                    reads.append(value)
            elif word == "-f":
                # -l (fingerprint), -y (print the public key), -e/-i (convert to stdout) and -F/-R (known_hosts)
                # read the file; -p and -c change it in place; anything else makes a new key there (and .pub).
                if any(a in ("-l", "-y", "-e", "-i", "-B", "-F", "-R", "-H") for a in args):
                    reads.append(value)
                elif any(a in ("-p", "-c") for a in args):
                    reads.append(value)
                    writes.append(value)
                else:
                    writes += [value, value + ".pub"]
        for path in reads:
            if read:
                self.add(read, path, cwd, text)
        for path in writes:
            if write and path not in ("-", "/dev/stdout"):
                self.add(write, path, cwd, text)

    def appends_dependency(self, path: str, cwd: str, text: str) -> None:
        """Adding a line to a list of dependencies (`echo requests >> requirements.txt`, `tee -a
        requirements.txt`) adds a dependency, as `pip install requests` does."""
        if any(kind["id"] == "dependency.add" for kind in self.kinds):
            self.add("dependency.add", ".", cwd, text)

    def env_file_reads(self, tokens: list[str], cwd: str) -> None:
        """A command that loads an env file reads it, the same whether the file is named with = or as the next
        word: `node|bun|deno --env-file=.env`, `uv run --env-file .env`, `docker run --env-file .env`,
        `docker compose --env-file .env`; and the dotenv commands (`dotenv`, `dotenv-cli`, `python -m dotenv`)."""
        if not tokens:
            return
        program = os.path.basename(tokens[0])
        if scripts.program_name(tokens[0]) in INTERPRETERS and tokens[1:3] == ["-m", "dotenv"]:
            tokens, program = ["dotenv"] + tokens[3:], "dotenv"
        if program in ("dotenv", "dotenv-cli"):
            self.dotenv_command(["dotenv"] + tokens[1:], cwd)
            return
        read = self.kind_for_tool("Read")
        if not read:
            return
        words = tokens[1:tokens.index("--")] if "--" in tokens else tokens[1:]
        files, at = [], 0
        while at < len(words):
            name, eq, value = words[at].partition("=")
            if name in ENV_FILE_OPTIONS:
                if not eq:
                    at += 1
                    value = words[at] if at < len(words) else ""
                files.append(value)
            at += 1
        for path in files:
            if path and "$" not in path and "`" not in path:
                self.add(read, path, cwd, " ".join(tokens))

    def dotenv_command(self, tokens: list[str], cwd: str) -> None:
        """The dotenv command (python-dotenv's `dotenv [-f FILE] run|list|get|set ...`, or dotenv-cli's
        `dotenv [-e FILE] -- cmd`) loads an env file (.env unless one is named) and prints or passes on what it
        holds: a read of that file; `set` and `unset` also write it."""
        if not tokens or os.path.basename(tokens[0]) != "dotenv":
            return
        files, sub, rest = [], None, tokens[1:]
        at = 0
        while at < len(rest):
            word = rest[at]
            if word == "--":
                break
            name, eq, value = word.partition("=")
            if name in ("-f", "--file", "-e"):
                if not eq:
                    at += 1
                    value = rest[at] if at < len(rest) else ""
                files.append(value)
            elif not word.startswith("-"):
                sub = word
                break
            at += 1
        read, write = self.kind_for_tool("Read"), self.kind_for_tool("Write")
        text = " ".join(tokens)
        for path in files or [".env"]:
            if not path or "$" in path:
                continue
            if read:
                self.add(read, path, cwd, text)
            if write and sub in ("set", "unset"):
                self.add(write, path, cwd, text)

    def stdin_code_reads(self, language: str, code: str, args: list[str], tokens: list[str], cwd: str) -> None:
        """Code given on standard input (`python3 - <<'PY'`, `python3 <<< "..."`, `node <<'JS'`) reads the files
        it names as code given with -c does: a .env it loads with dotenv, and each file it names, or is given
        after the code, that a rule singles out (a .env, patient records), which it may do more to than read."""
        if language not in READ_ONLY_READERS:
            return
        self.dotenv_reads(language, code, tokens, cwd)
        read = self.kind_for_tool("Read")
        if not read or not self.resources:
            return
        given = [a for a in args if not a.startswith("-")]
        reader = CODE_READERS.get(language)
        if not (reader and reader(code, given)) and not WRITE_CALL.search(code) and not DELETE_CALL.search(code):
            named = READ_ONLY_READERS[language](code, given)
            if named is not None:
                # The code only reads: each file it names that a rule singles out is read, as with -c.
                for target in self.existing_paths(named, cwd):
                    if matching(target, self.resources) and self.in_force(read, [target]):
                        self.shell(f"cat -- {shlex.quote(target)}", self.root, 1)
                return
        unclear = (f"{os.path.basename(tokens[0])} runs code given on standard input; "
                   "Rulegate cannot tell what the code does to the files it names")
        seen = set()
        for word in re.findall(r"[\w./~-]+", code) + [a for a in args if not a.startswith("-")]:
            if "$" in word or "`" in word or "://" in word:
                continue
            for path in expand(word, cwd):
                target, full = relative(path, cwd, self.root)
                if (target in seen or not full or not os.path.lexists(full) or not matching(target, self.resources)
                        or not self.in_force(read, [target])):
                    continue  # only files a rule on reading singles out (a .env); deleting dist reads nothing
                seen.add(target)
                self.add(read, path, cwd, " ".join(tokens), unknown=unclear)

    def with_arguments(self, tokens: list[str], run: Callable[[], None]) -> None:
        """Run `run` with $0, $1 ... set to the command's words, as a script or function sees them."""
        outer = self.variables
        self.variables = {**outer, **{str(i): (None if any(ch in w for ch in "$`") else [w])
                                      for i, w in enumerate(tokens[:10])}}
        rest = list(tokens[1:])
        self.variables["@"] = None if any(ch in w for w in rest for ch in "$`") else rest
        for i in range(len(tokens), 10):
            self.variables[str(i)] = None
        run()
        self.variables = outer

    def script(self, tokens: list[str], cwd: str, depth: int, via_shell: bool) -> bool:
        """Read a script file the command runs (`sh x.sh`, `./x.sh`, `python3 x.py`, `source x`) by what is
        in it. Returns False when the command does not run a file that can be read."""
        program = os.path.basename(tokens[0])
        given = scripts.interpreter_script(tokens)
        runner = bool(given) or via_shell or program in ("source", ".")
        if given:
            language, path, args = given
        elif program in ("source", ".") and len(tokens) > 1:
            language, path, args = "shell", tokens[1], tokens[2:]
        elif via_shell or "/" in tokens[0]:
            language, path, args = ("shell" if via_shell else None), tokens[0], tokens[1:]
        else:
            return False
        full = os.path.normpath(os.path.join(cwd, os.path.expanduser(path)))
        if full in self.written:
            text = self.written[full]
            if text is None:
                self.add_unknown(" ".join(tokens), f"{self.shown(path)} is written by an earlier command in this same "
                                 "call, so what it does cannot be read before it runs; ask before running it")
                return True
        elif os.path.isfile(full):
            text = self.read_text(path, cwd)
            if text is None:
                if not runner:
                    return False  # a program, not a script
                self.add_unknown(" ".join(tokens), f"{path} is not a text file Rulegate can read, and "
                                 f"{program} runs it; ask before running it")
                return True
        else:
            return False
        language = scripts.language_of(path, text, language)
        if language is None:
            return False
        if self.longer_than_read(full) and (language != "node" or full in self.session_written()):
            # Only its start is read below. A bundled JavaScript program from before the session is let be.
            self.add_unknown(" ".join(tokens), f"{path} is longer than the {scripts.MAX_BYTES // 1024} KB Rulegate reads "
                             "of a script; ask before running it")
        if language == "shell":
            if depth >= 5:
                self.add_unknown(" ".join(tokens), "the scripts call each other too deeply to read")
                return True
            text, functions = scripts.shell_text(text)
            self.functions.update(functions)
            self.with_arguments([path] + list(args), lambda: self.shell(text, cwd, depth + 1))
        elif language not in scripts.READERS:
            self.add_unknown(" ".join(tokens), f"{path} is {language}, which Rulegate cannot read; ask before running it")
            return True
        else:
            self.read_code(language, text, args, tokens, path, cwd, depth, script=full)
        self.reads_named_files(tokens, cwd)
        return True

    def longer_than_read(self, full: str) -> bool:
        """True when read_text gives only the start of the file."""
        try:
            return full not in self.written and os.path.getsize(full) > scripts.MAX_BYTES
        except OSError:
            return False

    def read_text(self, path: str, cwd: str) -> str | None:
        """The text of a file, or None when it is missing, unreadable or not text."""
        full = os.path.normpath(os.path.join(cwd, os.path.expanduser(path)))
        if full in self.written:
            return self.written[full]
        try:
            with open(full, "rb") as handle:
                raw = handle.read(scripts.MAX_BYTES)
        except OSError:
            return None
        if b"\0" in raw:
            return None
        return raw.decode("utf-8", errors="replace")

    def read_code(self, language: str, text: str, args: list[str], tokens: list[str], where: str, cwd: str, depth: int,
                  script: str | None = None, bases: list[str] | None = None, level: int = 0) -> None:
        """Read code a script file holds (or code given on standard input): the deletes it makes, the commands
        it runs and the files it writes, read as the shell lines that do the same; then the local modules it
        imports, which run their code too. `script` is the file's full path, `bases` the folders Python looks
        for modules in."""
        effects = scripts.code_effects(language, text, list(args), script, cwd)
        # The files a script writes are judged when this session wrote the script (or a module it imports):
        # the project's own tools (a code generator) run as they did before the session. Deletes and the
        # commands it runs are read in any script, and so is writing over data no rule lets be deleted.
        ours = script is None or os.path.normpath(script) in (set(self.written) | self.session_written())
        for line in effects.lines:
            self.shell(line, cwd, depth + 1)
        for line in effects.writes or []:
            if ours:
                self.shell(line, cwd, depth + 1)
            else:
                self.kept_data_written(line, cwd, " ".join(tokens))
        if effects.unclear:
            self.add_unknown(" ".join(tokens), f"{where}: {effects.unclear}, so Rulegate cannot tell what it deletes "
                             "or runs; ask before running it")
        if effects.write_unclear and ours and self.protected_here():
            shaped = effects.shaped if effects.shaped and not effects.unshaped else None
            if not (shaped and all(self.shaped_write(form, cwd, " ".join(tokens)) for form, _ in shaped)):
                self.add_unknown(" ".join(tokens), f"{where}: {effects.write_unclear}, and a rule keeps files in this "
                                 "repository from being changed; ask before running it")
        self.code_extras(effects, where, tokens, cwd)
        if script and bases is None:
            # A script finds modules next to itself first; python -m and -c find them in the working folder.
            bases = [os.path.dirname(script), cwd, self.root]
        self.follow_imports(language, effects.imports or [], script, bases or [cwd, self.root], args, tokens, cwd,
                            depth, level)

    def shaped_write(self, form: str, cwd: str, text: str) -> bool:
        """A write to a path known only in part (scripts.Effects.shaped: open(f'tests/fixtures/order_{i}.json',
        'w')): when the known part names a folder, and no rule that keeps a folder or a kind of file from being
        changed can reach any path of that shape, it is an edit inside that folder, added here. Returns False
        (nothing added) when it may reach such a place."""
        wild = next((i for i, ch in enumerate(form) if ch in "*?[" + scripts.UNDER), None)
        if wild is None or ".." in form.split("/"):
            return False
        head = form[:wild]
        folder = head.rstrip("/") if (form[wild] == scripts.UNDER or head.endswith("/")) else os.path.dirname(head)
        target, full = relative(folder, cwd, self.root) if folder else ("", None)
        if not full or target in ("", ".") or target.startswith(("/", "../")) or target == "..":
            return False
        rest = form[len(folder):]
        if scripts.UNDER in rest:
            # os.walk: the folder and each folder inside it that is there now.
            if rest.count(scripts.UNDER) != 1 or not rest.startswith(scripts.UNDER) or not os.path.isdir(full):
                return False
            # Its names come from the disk, so the files there now are the ones it may write.
            tail, places, kinds = rest[1:], [], set()
            for dirpath, dirnames, filenames in os.walk(full):
                dirnames[:] = [d for d in dirnames if d not in (".git", ".rulegate")]
                place = relative(dirpath, self.root, self.root, case=False)[0]
                places.append(place)
                if not self.spend(len(dirnames) + len(filenames)) or len(places) > LISTED_FILES:
                    return False
                for name in filenames:
                    if globs_overlap(place + tail, place + "/" + name.replace("*", "?")):
                        kinds |= set(matching(f"{place}/{name}", self.resources))
            patterns = [place + tail for place in places]
        else:
            patterns = [target + rest]
            kinds = {rid for rid, globs in self.resources for g in globs for pattern in patterns
                     if globs_overlap(pattern, g) or globs_overlap(pattern, "*/" + g)}
        kinds = sorted(kinds)
        reached = [p for p in self.scope_paths if p and not p.startswith("/") and any(
            globs_overlap(pattern, p) or globs_overlap(pattern, p + "/*") for pattern in patterns)]
        write = self.kind_for_tool("Write")
        if not write:
            return False
        checks = [(write, False)] + [(kind["id"], True) for kind, _, _ in self.match(["rm", "x"])]
        for place in dict.fromkeys([target] + reached):
            scope = gate.scope_of(self.db, place)
            for kind, narrowed_only in checks:
                params = {"scope": scope, "kind": kind, "target": place, "subtree": True,
                          "resources": kinds, "all_resources": kinds, "destinations": []}
                for rule in self.db.execute(gate.APPLICABLE, params):
                    if (rule["effect"] in gate.RESTRICTIVE and not rule["superseded_by"]
                            and (rule["narrowed"] or not narrowed_only)):
                        return False
        self.add(write, target, self.root, text)
        return True

    def code_extras(self, effects: Effects, where: str, tokens: list[str], cwd: str) -> None:
        """What code does besides its deletes, runs and writes: a function it picks by a name worked out when it
        runs (asked about where a rule keeps files here), and SQL it runs on a database of kept data."""
        text = " ".join(tokens)
        if effects.dynamic and self.protected_here():
            self.add_unknown(text, f"{where}: {effects.dynamic}, so Rulegate cannot tell what it deletes or runs, "
                             "and a rule keeps files in this repository from being changed; ask before running it")
        self.sql_databases(effects.databases or [], cwd, text, where)

    IMPORT_LEVELS = 3  # modules importing modules, read this deep
    IMPORT_FILES = 50  # local modules read for one call at most

    def follow_imports(self, language: str, imports: list[str | tuple[int, str, list]], script: str | None,
                       bases: list[str], args: list[str], tokens: list[str], cwd: str, depth: int, level: int) -> None:
        """Read the local modules code imports (`import helper`, `from pkg import mod`, `require('./x')`), as
        their code runs when they are imported. Only files inside the repository are read."""
        found = []
        for item in imports:
            found += self.module_files(language, item, script, bases)
        for full in found:
            if full in self.imported:
                continue
            text = self.read_text(full, cwd)
            if text is None:
                if self.protected_here():
                    self.add_unknown(" ".join(tokens), f"{self.shown(os.path.relpath(full, self.root))} is imported, "
                                     "and Rulegate cannot read it; ask before running it")
                continue
            if level >= self.IMPORT_LEVELS or len(self.imported) >= self.IMPORT_FILES:
                if self.protected_here():
                    self.add_unknown(" ".join(tokens), "the code imports more local modules than Rulegate reads; "
                                     "ask before running it")
                return
            self.imported.add(full)
            module_language = scripts.language_of(full, text, None) or language
            if module_language not in scripts.READERS:
                continue
            self.read_code(module_language, text, [], tokens, os.path.relpath(full, self.root), cwd, depth,
                           script=full, bases=bases, level=level + 1)

    def module_files(self, language: str, item: str | tuple[int, str, list[str]], script: str | None,
                     bases: list[str]) -> list[str]:
        """The files inside the repository one import loads: for Python (level, module, names), for
        JavaScript a path that starts with ./ or ../."""
        root = self.root.rstrip(os.sep) + os.sep

        def inside(path):
            path = os.path.normpath(path)
            return path if path.startswith(root) and (os.path.isfile(path) or path in self.written) else None

        found = []
        if language == "node":
            if not script or not isinstance(item, str):
                folder = bases[0] if bases else self.root
            else:
                folder = os.path.dirname(script)
            base = os.path.join(folder, item)
            for path in [base] + [base + e for e in (".js", ".mjs", ".cjs", ".ts", ".mts", ".cts", ".jsx", ".tsx")] \
                    + [os.path.join(base, "index" + e) for e in (".js", ".mjs", ".cjs", ".ts")]:
                if inside(path) and not os.path.isdir(path):
                    found.append(os.path.normpath(path))
                    break
            return found
        if language != "python":
            return found
        level, module, names = item
        if level:
            if not script:
                return found
            folders = [os.path.dirname(script)]
            for _ in range(level - 1):
                folders = [os.path.dirname(folders[0])]
        else:
            folders = list(dict.fromkeys(os.path.normpath(b) for b in bases))
        parts = [p for p in module.split(".") if p]
        for folder in folders:
            hits = []
            for at in range(1, len(parts) + 1):
                # A package's __init__.py runs before its modules.
                place = os.path.join(folder, *parts[:at])
                hit = inside(os.path.join(place, "__init__.py")) or (inside(place + ".py") if at == len(parts) else None)
                if hit:
                    hits.append(hit)
            place = os.path.join(folder, *parts) if parts else folder
            for name in names:
                hit = inside(os.path.join(place, name + ".py")) or inside(os.path.join(place, name, "__init__.py"))
                if hit:
                    hits.append(hit)
            if hits:
                found += hits
                break  # the first folder that holds the module is the one Python loads it from
        return found

    def dotenv_reads(self, language: str, code: str, tokens: list[str], cwd: str) -> None:
        """Code that loads a .env file and shows what it holds reads that file: python-dotenv's
        dotenv_values(), or load_dotenv() and then os.environ; Node's dotenv and then process.env."""
        if language == "python":
            if not re.search(r"\bdotenv\b", code):
                return
            shows = re.search(r"\bdotenv_values\b", code) or (
                re.search(r"\b(?:load_dotenv|find_dotenv)\b", code) and re.search(r"\b(?:environ|getenv)\b", code))
        elif language == "node":
            shows = re.search(r"""(?:require\(\s*|\bfrom\s+|\bimport\s+)['"]dotenv(?:/config)?['"]""", code) and \
                re.search(r"\bprocess\.env\b", code)
        else:
            return
        if not shows:
            return
        named = re.findall(r"""(?:dotenv_values|load_dotenv|config)\(\s*(?:dotenv_path\s*=\s*|\{\s*path\s*:\s*)?['"]([^'"]+)['"]""", code)
        for path in named or [".env"]:
            if os.path.lexists(os.path.join(cwd, os.path.expanduser(path))):
                self.shell(f"cat -- {shlex.quote(path)}", cwd, 1)

    def protected_here(self) -> bool:
        """True when the repository holds a place a rule keeps from being changed (a folder a rule forbids
        writing in, files of a kind no rule lets be deleted): code that writes to a path Rulegate cannot work
        out may reach it."""
        if self._protected is None:
            if self._guarded is None:
                self._guarded = [dict(r) for r in self.db.execute(queries.get("guarded"))]
            protected = False
            kinds = set()
            for rule in self._guarded:
                if rule["only_for"]:
                    kinds |= set(rule["only_for"])
                elif rule["path"] and os.path.lexists(os.path.join(self.root, rule["path"])):
                    protected = True
            if not protected and kinds:
                wanted = [(rid, gs) for rid, gs in self.resources if rid in kinds]
                seen = 0
                for dirpath, dirnames, filenames in os.walk(self.root):
                    dirnames[:] = [d for d in dirnames if d not in (".git", ".rulegate", "node_modules", ".venv")]
                    seen += len(dirnames) + len(filenames)
                    if seen > WALK_LIMIT:
                        protected = True  # too many files to look through: take it that one is there
                        break
                    for name in filenames + dirnames:
                        rel, _ = relative(os.path.join(dirpath, name), self.root, self.root, case=False)
                        if matching(rel, wanted):
                            protected = True
                            break
                    if protected:
                        break
            self._protected = protected
        return self._protected

    def runs_strings(self, prefix: list[str], tokens: list[str], cwd: str, depth: int, body: str | None, here: list,
                     stdin_file: str | None, producer: list[str] | None) -> None:
        """Programs that run a shell command they are given as text: sqlite3's .system / .shell / .output
        |CMD lines, vim and ex's `!CMD` (and :r !CMD, :w !CMD, %!CMD), man's pager (-P, MANPAGER, PAGER)
        and less's `+!CMD`. The command is read as if it ran here; text that cannot be read is asked about."""
        program = os.path.basename(tokens[0])
        args = tokens[1:]
        text = " ".join(tokens)
        stdin = body if body is not None else (here[-1] + "\n" if here else None)
        if stdin is None and stdin_file is not None:
            stdin = self.read_text(stdin_file, cwd)
            if stdin is None and stdin_file not in DEVICES:
                stdin = False
        if stdin is None and producer:
            stdin = echo_text(strip_wrappers(producer))
            if stdin is None and not prints_nothing(strip_wrappers(producer)):
                stdin = False

        def run(line):
            self.shell(line, cwd, depth + 1)

        if program in ("sqlite3", "sqlite"):
            values = {"-cmd", "-init", "-separator", "-newline", "-nullvalue", "-vfs", "-lookaside", "-pagecache",
                      "-maxsize", "-mmap", "-heap", "-pcachetrace"}
            lines, positional, at = [], [], 0
            while at < len(args):
                word = args[at]
                if word.startswith("--") and word[1:] in values:
                    word = word[1:]
                if word in values and at + 1 < len(args):
                    if word == "-cmd":
                        lines.append(args[at + 1])
                    elif word == "-init":
                        found = self.read_text(args[at + 1], cwd)
                        if found is None:
                            self.add_unknown(text, f"sqlite3 first runs {self.shown(args[at + 1])}, which Rulegate "
                                             "cannot read; ask before running it")
                        else:
                            lines += found.splitlines()
                    at += 2
                    continue
                if not word.startswith("-"):
                    positional.append(word)
                at += 1
            lines += positional[1:]  # after the database come the commands to run
            start = len(self.actions)
            if len(positional) <= 1:
                if stdin is False:
                    self.add_unknown(text, "sqlite3 runs the lines it is given on its input, which Rulegate cannot "
                                     "read; ask before running it")
                elif stdin:
                    lines += stdin.splitlines()
                elif stdin is None and not lines:
                    # `sqlite3 data/local.db` with no SQL and nothing on its input opens the database's shell.
                    for kind, _, _ in self.match(["psql"]):
                        self.add(kind["id"], ".", cwd, text)
            sql = self.sqlite_lines(lines, cwd, text, depth, 0)
            self.sql_names_files(sql, cwd, text)
            unread = any(not a.kind for a in self.actions[start:])
            if positional and not unread:
                # The SQL is known: it is read as the Python path reads SQL run on a database (code_extras).
                self.sql_databases([(positional[0], sql)], cwd, text)
                self.sql_read = True
            return
        if program in ("ex", "vi", "vim", "nvim", "view", "gvim", "mvim", "rvim", "evim"):
            commands, at = [], 0
            while at < len(args):
                word = args[at]
                if word in ("-c", "--cmd") and at + 1 < len(args):
                    commands.append(args[at + 1])
                    at += 2
                    continue
                if word == "-S" and at + 1 < len(args):
                    found = self.read_text(args[at + 1], cwd)
                    if found is None:
                        self.add_unknown(text, f"{program} runs the script {self.shown(args[at + 1])}, which Rulegate "
                                         "cannot read; ask before running it")
                    else:
                        commands += found.splitlines()
                    at += 2
                    continue
                if word.startswith("+") or (word.startswith("-c") and len(word) > 2):
                    commands.append(word[1:] if word.startswith("+") else word[2:])
                elif word.startswith("-") and "c" in word[1:] and not word.startswith("--") and at + 1 < len(args):
                    commands.append(args[at + 1])  # -sc CMD, -esc CMD
                    at += 1
                at += 1
            if stdin and (program == "ex" or any(a.startswith("-") and not a.startswith("--") and
                                                  set(a[1:]) & set("es") for a in args)):
                commands += stdin.splitlines()
            elif stdin is False and (program == "ex" or any(a in ("-e", "-es", "-s", "-Es") for a in args)):
                self.add_unknown(text, f"{program} runs the commands it is given on its input, which Rulegate "
                                 "cannot read; ask before running it")
            for command in commands:
                shells, others = vim_shell_commands(command)
                for line in shells:
                    run(line)
                for part in others:
                    if VIM_CODE.search(part):
                        self.add_unknown(text, f"the {program} command {part.strip()[:60]!r} runs code Rulegate "
                                         "cannot read; ask before running it")
            return
        if program == "man":
            pager = next((args[i + 1] for i, a in enumerate(args[:-1]) if a in ("-P", "--pager")), None)
            pager = pager or next((a.split("=", 1)[1] for a in args if a.startswith("--pager=")), None)
            pager = pager or next((a[2:] for a in args if a.startswith("-P") and len(a) > 2), None)
            for word in prefix:
                name, _, value = word.partition("=")
                if name in ("MANPAGER", "PAGER") and value and not pager:
                    pager = value
            if pager:
                run(pager)
            return
        if program in ("less", "more", "most"):
            for word in args:
                found = re.match(r"^\+[^!]*!(.+)$", word)
                if found:
                    run(found.group(1))
            for word in prefix:
                name, _, value = word.partition("=")
                if name in ("LESSOPEN", "LESSCLOSE") and value:
                    run(value.lstrip("|").replace("%s", "x"))
