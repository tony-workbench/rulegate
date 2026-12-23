"""What a program does beyond the files it names: what leaves the machine, what tests and package scripts run, what is written."""

from __future__ import annotations

import fnmatch
import itertools
import json
import os
import re
import shlex
from collections.abc import Callable

from .. import scripts
from .code import go_commands
from .paths import LISTED_FILES, expand, matching, relative
from .programs import (
    ASSIGNMENT, COMPRESSORS, INTERPRETERS, MAKES, OPTION_VALUES, PACKAGE_RUNNERS, SHELLS, UNKNOWN_INPUT, operands,
    strip_wrappers, take_global_options,
)
from .syntax import echo_text, echoed_words
from .tools import (
    DATABASE_CLIENTS, READ_ONLY, REMOTE_PLACE, archive_sources, export_sources, network_place, nox_runs,
    served_folder, tox_commands, uploaded_files,
)

PARALLEL_VALUE_OPTIONS = {"-j", "--jobs", "-S", "--sshlogin", "--sshloginfile", "--slf", "-I", "-n", "--max-args", "-N",
                          "-L", "--max-lines", "-d", "--delimiter", "-a", "--arg-file", "-C", "--colsep", "--joblog",
                          "--results", "--res", "--tmpdir", "--timeout", "--delay", "--retries", "--env", "--workdir",
                          "--wd", "-E", "--tag-string", "--termseq", "--memfree", "--load", "--nice", "--basefile",
                          "--bf", "--return", "--transfer-file", "--tf", "--sshdelay", "--block", "--rpl", "--halt"}
# Paths that are standard input: a script read from one is what the command is given there.
STDIN_PATHS = {"/dev/stdin", "/dev/fd/0", "/proc/self/fd/0"}

# Test runners and the files they load.
JS_TEST_RUNNERS = {"jest", "vitest", "mocha", "ava", "jasmine", "karma", "playwright", "cypress", "tap", "uvu"}
JS_EXTENSIONS = {".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts"}
TEST_FILES_PYTHON = ("conftest.py", "test_*.py", "*_test.py", "tests.py")
TEST_FILES_JS = tuple(f"{stem}{ext}" for ext in JS_EXTENSIONS for stem in
                      ("*.test", "*.spec", "*.config", "jest.setup", "setupTests", "vitest.setup", "*.setup",
                       "test", "tests"))

# The installer's own packages: upgrading them changes the tooling, not what the project depends on.
PIP_TOOLING = {"pip", "setuptools", "wheel"}
# pip install options that take the next word as their value.
PIP_VALUE_OPTIONS = {"-i", "--index-url", "--extra-index-url", "-f", "--find-links", "-t", "--target", "--prefix",
                     "--root", "--python-version", "--platform", "--implementation", "--abi", "--src", "--upgrade-strategy",
                     "--progress-bar", "--log", "--proxy", "--retries", "--timeout", "--exists-action", "--trusted-host",
                     "--cert", "--client-cert", "--cache-dir", "--report", "--python", "-C", "--config-settings",
                     "--only-binary", "--no-binary", "--global-option", "--install-option"}

# Programs that print the files they are given to standard output (as they are, packed or encoded).
PIPE_PRINTERS = {"cat", "head", "tail", "gzip", "zcat", "gunzip", "bzip2", "bzcat", "xz", "xzcat", "zstd", "zstdcat",
                 "base64", "pv", "dd", "tac", "openssl", "gpg", "lz4", "zip"}

# package.json scripts npm, yarn, pnpm and bun run by themselves for each of their own commands.
_INSTALL_HOOKS = ["preinstall", "install", "postinstall", "prepublish", "preprepare", "prepare", "postprepare"]
_PACK_HOOKS = ["prepack", "prepare", "postpack"]
LIFECYCLE_SCRIPTS = {
    "install": _INSTALL_HOOKS, "i": _INSTALL_HOOKS, "in": _INSTALL_HOOKS, "isntall": _INSTALL_HOOKS,
    "add": _INSTALL_HOOKS, "ci": _INSTALL_HOOKS, "clean-install": _INSTALL_HOOKS, "install-clean": _INSTALL_HOOKS,
    "rebuild": ["preinstall", "install", "postinstall", "prepare"], "rb": ["preinstall", "install", "postinstall", "prepare"],
    "pack": _PACK_HOOKS,
    "publish": ["prepublishOnly", "prepack", "prepare", "postpack", "publish", "postpublish"],
    "pub": ["prepublishOnly", "prepack", "prepare", "postpack", "publish", "postpublish"],
    "link": _INSTALL_HOOKS, "ln": _INSTALL_HOOKS, "update": _INSTALL_HOOKS, "up": _INSTALL_HOOKS,
    "upgrade": _INSTALL_HOOKS, "dedupe": _INSTALL_HOOKS, "version": ["preversion", "version", "postversion"],
}

# A program's first word that says what leaves the machine, and the kinds that name it (the first the
# vocabulary has is used): `firebase deploy`, `hatch publish`, `docker push`.
LEAVE_WORDS = {"deploy": ("deploy", "publish"), "release": ("deploy", "publish"),
               "publish": ("package.publish", "publish"), "upload": ("package.publish", "publish"),
               "push": ("publish",)}
# `push` is a common word ("force push"): only these programs' push sends something away.
PUSH_PROGRAMS = {"docker", "podman", "nerdctl", "finch", "buildah", "skopeo", "helm", "hg", "oras", "crane", "cf",
                 "heroku", "dolt", "fossil", "bzr", "darcs", "jj", "sapling", "sl", "pijul"}
INFRA_WORDS = {("terraform", "apply"), ("terraform", "destroy"), ("tofu", "apply"), ("tofu", "destroy"),
               ("pulumi", "up"), ("pulumi", "destroy"), ("pulumi", "update")}
# Programs whose first word is text, a pattern or a file, not a subcommand.
NOT_SUBCOMMANDS = {"echo", "printf", "grep", "egrep", "fgrep", "rg", "ag", "ack", "man", "which", "type", "command",
                   "help", "info", "tldr", "sed", "awk", "gawk", "less", "more", "head", "tail", "cat", "test", "[",
                   "git", "cd", "ls", "find", "fd", "xargs", "tee", "touch", "mkdir", "cp", "mv", "rm", "say", "open",
                   "code", "vim", "vi", "nano", "emacs", "time", "sudo", "env", "true", "false", "export", "set"}


class ProgramEffects:
    def download(self, text: str, cwd: str) -> None:
        """Add the kind the vocabulary gives curl's download, at the working folder."""
        for kind, _, _ in self.match(["curl", "https://example.org"]):
            self.add(kind["id"], ".", cwd, text)

    def copied_reads(self, read: str, paths: list[str], cwd: str, text: str, excludes: list[str]) -> None:
        """Each file a rule on reading singles out (a .env) that a copy or archive of these paths takes, hidden
        and ignored files too, less what its exclude patterns name, is read. Other files add nothing: the copy
        itself is read as the vocabulary says (cp, scp to another machine)."""
        def kept(target):
            return relative(target, self.root, self.root, case=False)[0] if target.startswith("/") else target
        for path in paths:
            target, full = relative(path, cwd, self.root)
            if not full:
                continue
            if not os.path.lexists(full):
                # A file that is not there yet is still read when the copy runs, as `cp x.pem dest` names it.
                if matching(target, self.resources) and self.in_force(read, [target]):
                    self.add(read, path, cwd, text)
                continue
            if not os.path.isdir(full):
                if matching(target, self.resources) and not any(fnmatch.fnmatch(os.path.basename(full), x)
                                                                for x in excludes) and self.in_force(read, [target]):
                    self.add(read, path, cwd, text)
                continue
            found = self.searched_files(full, True, True, [], excludes, [], [])
            if found is None:
                self.add_unknown(text, "the copy reaches too many files to check one by one; ask before running it")
                continue
            for file in found:
                if self.in_force(read, [kept(file)]):
                    self.add(read, file, cwd, text)

    def copied_over(self, program: str, sources: list[str], tokens: list[str], cwd: str) -> list[str]:
        """The files that already exist where rsync or ditto copies files to (the last path it is given):
        each is written over with the copy, which for kept data loses what it held."""
        named = [w for w in tokens[1:] if not w.startswith("-")]
        if not named or REMOTE_PLACE.match(named[-1]) or "$" in named[-1]:
            return []
        dest = os.path.join(cwd, os.path.expanduser(named[-1]))
        found = []
        for source in sources:
            full = os.path.join(cwd, os.path.expanduser(source))
            if not os.path.lexists(full) or "$" in source:
                continue
            if not os.path.isdir(full):
                there = os.path.join(dest, os.path.basename(full)) if os.path.isdir(dest) else dest
                if os.path.isfile(there):
                    found.append(there)
                continue
            into = dest if source.endswith("/") or program == "ditto" else \
                os.path.join(dest, os.path.basename(os.path.normpath(full)))
            for dirpath, dirnames, filenames in os.walk(full):
                dirnames[:] = [d for d in dirnames if d != ".git"]
                if not self.spend(len(filenames) + len(dirnames)):
                    return found
                for name in filenames:
                    there = os.path.join(into, os.path.relpath(os.path.join(dirpath, name), full))
                    if os.path.isfile(there):
                        found.append(there)
        return found[:LISTED_FILES]

    def moves_own_files(self, tokens: list[str], cwd: str) -> bool:
        """True when every file `mv` moves was written by the session: earlier in this call, or in an earlier
        call that ran."""
        args = tokens[1:]
        words = operands(args)
        folder = any(t in ("-t", "--target-directory") or t.startswith("--target-directory=") for t in args)
        sources = [w for w in (words if folder else words[:-1])
                   if not (folder and w == next((args[i + 1] for i, t in enumerate(args[:-1])
                                                 if t in ("-t", "--target-directory")), None))]
        if not sources:
            return False
        own = set(self.written) | self.session_written()
        for word in sources:
            if any(ch in word for ch in "$`*?["):
                return False
            _, full = relative(word, cwd, self.root)
            if not full or full not in own:
                return False
        return True

    def compresses(self, tokens: list[str], cwd: str) -> bool:
        """gzip, bzip2, xz, zstd and lz4 (and their un- forms) read each file they are given and write it packed
        (data.csv.gz) or unpacked beside it; gzip, bzip2 and xz then delete the file they read, unless told to keep
        it (-k) or to print to standard output (-c). Listing or testing (-l, -t) only reads. Returns True when read."""
        program = os.path.basename(tokens[0])
        ending, keeps, unpacks = COMPRESSORS[program]
        flags, files, at = set(), [], 1
        while at < len(tokens):
            word = tokens[at]
            if word == "--":
                files += tokens[at + 1:]
                break
            if word.startswith("--"):
                flags.add(word.split("=", 1)[0])
                if word in ("--suffix", "--output") and at + 1 < len(tokens):
                    return False  # a name of its own for what it writes: read as any command
            elif word.startswith("-") and len(word) > 1:
                if any(ch in word[1:] for ch in "oSL#"):
                    return False
                flags |= {"-" + ch for ch in word[1:] if not ch.isdigit()}
            else:
                files.append(word)
            at += 1
        if not files:
            return False  # it packs what is piped into it
        read, write = self.kind_for_tool("Read"), self.kind_for_tool("Write")
        text = " ".join(tokens)
        unpacks = unpacks or bool(flags & {"-d", "--decompress", "--uncompress"})
        only_reads = bool(flags & {"-l", "--list", "-t", "--test", "-c", "--stdout", "--to-stdout"})
        keeps = (keeps and "--rm" not in flags) or bool(flags & {"-k", "--keep"})
        for word in files:
            for path in expand(word, cwd):
                if read:
                    self.add(read, path, cwd, text)
                if only_reads:
                    continue
                out = (path[:-len(ending)] if path.endswith(ending) else path + ".out") if unpacks else path + ending
                if write:
                    self.add(write, out, cwd, text)
                if not keeps:
                    for kind, _, _ in self.match(["rm", "-r", path] if "-r" in flags or "--recursive" in flags
                                                 else ["rm", path]):
                        self.add(kind["id"], path, cwd, text)
        return True

    def touch_creates(self, tokens: list[str], cwd: str) -> list[str] | None:
        """`touch` on a file that is there only sets its times; only the files it makes are writes. Returns the
        command with the files it only stamps left out, or None when it makes none (`touch .env` on the .env
        that is there). A file an earlier command of this call deletes or moves away is made again."""
        values = OPTION_VALUES["touch"]
        keep, at, gone = [tokens[0]], 1, {a.target for a in self.actions if a.kind and a.kind.split(".")[0] == "delete"}
        made = False
        while at < len(tokens):
            word = tokens[at]
            if word.startswith("-") and word != "-":
                keep.append(word)
                if word in values and at + 1 < len(tokens):
                    keep.append(tokens[at + 1])
                    at += 1
                at += 1
                continue
            full = os.path.normpath(os.path.join(cwd, os.path.expanduser(word)))
            if any(ch in word for ch in "$`*?[") or not os.path.lexists(full) or full in self.written \
                    or relative(word, cwd, self.root)[0] in gone:
                keep.append(word)
                made = True
            at += 1
        return keep if made else None

    def made_parents(self, tokens: list[str], cwd: str) -> None:
        """`mkdir -p a/b/c` makes each folder above c that is not there too: each is a write of a new folder,
        so the folders are the session's own (rm -rf a later)."""
        args = tokens[1:]
        if not any(t in ("-p", "--parents") or (t.startswith("-") and not t.startswith("--") and "p" in t) for t in args):
            return
        write = self.kind_for_tool("Write")
        if not write:
            return
        for word in operands(args, "mkdir"):
            if any(ch in word for ch in "$`*?["):
                continue
            target, full = relative(word, cwd, self.root)
            if not full or target.startswith("/") or target in ("", "."):
                continue
            parents = []
            parent = os.path.dirname(target.rstrip("/"))
            while parent and not os.path.lexists(os.path.join(self.root, parent)):
                parents.append(parent)
                parent = os.path.dirname(parent)
            for folder in reversed(parents):
                self.add(write, folder, self.root, " ".join(tokens))

    def python_module(self, tokens: list[str], cwd: str, depth: int) -> bool:
        """`python3 -m NAME` runs NAME.py (or NAME/__main__.py) from the working folder when it is there,
        as `python3 NAME.py` does. Returns True when such a file was read."""
        at = next((i for i, t in enumerate(tokens) if t == "-m" or (t.startswith("-") and not t.startswith("--")
                                                                     and t.endswith("m") and "c" not in t)), None)
        if at is None or at + 1 >= len(tokens):
            return False
        module, args = tokens[at + 1], tokens[at + 2:]
        if not re.fullmatch(r"[A-Za-z_][\w.]*", module):
            return False
        if module == "pytest" or module.startswith("pytest."):
            self.test_files(["pytest"] + args, cwd, depth)
            return False
        base = os.path.join(cwd, *module.split("."))
        for path in (base + ".py", os.path.join(base, "__main__.py")):
            full = os.path.normpath(path)
            if full in self.written or os.path.isfile(full):
                read = self.script(["python", full] + list(args), cwd, depth, False)
                if read:
                    # What the vocabulary says the module run is (python -m pipelines.run --dry-run is the dry run)
                    # holds as well as what its file does.
                    self.vocabulary(tokens, cwd)
                return read
        return False

    def package_settings(self, tokens: list[str], cwd: str) -> bool:
        """`npm pkg set scripts.x='rm -rf src'` writes package.json: what it sets is read by a later
        `npm run x` in the same call. Returns True for that command."""
        if os.path.basename(tokens[0]) != "npm":
            return False
        listed, cwd = take_global_options(tokens, cwd)
        words = listed[1:]
        if words[:2] == ["pkg", "set"]:
            pairs = [tuple(w.split("=", 1)) for w in words[2:] if "=" in w and not w.startswith("-")]
        elif words[:1] == ["set-script"] and len(words) >= 3:
            pairs = [("scripts." + words[1], words[2])]
        else:
            return False
        folder = cwd
        while not self.file_here(os.path.join(folder, "package.json"), cwd) and os.path.dirname(folder) != folder:
            folder = os.path.dirname(folder)
        if not self.file_here(os.path.join(folder, "package.json"), cwd):
            folder = cwd
        full = os.path.normpath(os.path.join(folder, "package.json"))
        known = full not in self.written or self.written[full] is not None
        text = self.read_text(full, cwd) if known else None
        try:
            data = json.loads(text) if text else ({} if known else None)
        except ValueError:
            data = None
        if isinstance(data, dict):
            for key, value in pairs:
                place, parts = data, key.split(".")
                for part in parts[:-1]:
                    if not isinstance(place.get(part), dict):
                        place[part] = {}
                    place = place[part]
                place[parts[-1]] = value
        kind = self.kind_for_tool("Write")
        if kind:
            self.add(kind, full, cwd, " ".join(tokens))
        self.written[full] = json.dumps(data) if isinstance(data, dict) else None
        return True

    def test_files(self, tokens: list[str], cwd: str, depth: int) -> None:
        """A test runner runs the test files and their set-up and config files. Those written in this call
        or earlier in the session (conftest.py, test_x.py, jest.config.js, x.test.js) are read as scripts."""
        program = os.path.basename(tokens[0]) if tokens else ""
        words = [t for t in tokens[1:] if not t.startswith("-")]
        if program in ("pytest", "py.test"):
            language, wanted = "python", TEST_FILES_PYTHON
        elif program in JS_TEST_RUNNERS or (program in ("node", "bun", "deno") and words[:1] == ["test"]) \
                or (program in ("node",) and "--test" in tokens):
            language, wanted = "node", TEST_FILES_JS
            words = words[1:] if words[:1] in (["test"], ["run"], ["watch"]) else words
        else:
            return
        written = set(self.written) | self.session_written()
        if not written:
            return
        places = []
        for word in words:
            path = os.path.normpath(os.path.join(cwd, os.path.expanduser(word.split("::")[0])))
            if os.path.exists(path) or path in written:
                places.append(path)
        places = places or [cwd]
        for full in sorted(written):
            name = os.path.basename(full)
            if not any(fnmatch.fnmatch(name, pattern) for pattern in wanted) and \
                    not ("/__tests__/" in full and language == "node" and os.path.splitext(name)[1] in JS_EXTENSIONS):
                continue
            inside = any(full == p or full.startswith(p.rstrip(os.sep) + os.sep) for p in places)
            # conftest.py and config files in a folder above the tests are loaded too.
            above = any(p.startswith(os.path.dirname(full).rstrip(os.sep) + os.sep) or p == os.path.dirname(full)
                        for p in places) and (name == "conftest.py" or ".config." in name or name.startswith("setup"))
            if not (inside or above):
                continue
            if not full.startswith(self.root.rstrip(os.sep) + os.sep):
                continue
            first = len(self.actions)
            self.script([language if language == "python" else "node", full], cwd, depth, False)
            self.unsure.update(range(first, len(self.actions)))

    def lifecycle(self, tokens: list[str], cwd: str, depth: int) -> bool:
        """Tools that run files of the project as part of what they do: npm install runs package.json's
        install scripts, pip install . runs setup.py, tox the commands in tox.ini, nox noxfile.py,
        pre-commit the entries of its config, go generate the //go:generate lines, cargo build build.rs,
        direnv .envrc. Those files are read when this session wrote them (in this call or an earlier one);
        one that cannot be read is asked about. Returns True when nothing more is to be read for the
        command (pip install of the project itself, which adds no dependency)."""
        if not tokens:
            return False
        written = set(self.written) | self.session_written()
        program = os.path.basename(tokens[0])
        listed, at = take_global_options(tokens, cwd)
        words = [t for t in listed[1:] if not t.startswith("-")]
        text = " ".join(tokens)

        def ours(path):
            return os.path.normpath(path) in written

        def run_lines(lines, folder, what):
            first = len(self.actions)
            for line in lines:
                self.shell(line, folder, depth + 1)
            self.unsure.update(range(first, len(self.actions)))

        def unreadable(what):
            self.add_unknown(text, f"{program} runs {what}, which this session wrote and Rulegate cannot read; "
                             "ask before running it")

        if program in PACKAGE_RUNNERS:
            sub = words[0] if words else ("install" if program == "yarn" else "")
            hooks = LIFECYCLE_SCRIPTS.get(sub)
            if program == "bun" and words[:2] == ["pm", "pack"]:
                hooks = LIFECYCLE_SCRIPTS["pack"]
            if not hooks:
                return False
            folder = at
            while not self.file_here(os.path.join(folder, "package.json"), at) and os.path.dirname(folder) != folder:
                folder = os.path.dirname(folder)
            manifest = os.path.normpath(os.path.join(folder, "package.json"))
            if not ours(manifest):
                return False
            source = self.read_text(manifest, at)
            try:
                scripts_given = (json.loads(source) or {}).get("scripts") if source else None
            except (ValueError, AttributeError):
                scripts_given = None
            if not isinstance(scripts_given, dict):
                if source is None:
                    unreadable("the install scripts of package.json")
                return False
            run_lines([scripts_given[h] for h in hooks if isinstance(scripts_given.get(h), str)], folder,
                      "package.json")
            return False
        pip = None
        if program in ("pip", "pip3") or re.fullmatch(r"pip3?(\.\d+)?", program):
            pip = tokens[1:]
        elif scripts.program_name(tokens[0]) in ("python", "pypy") and tokens[1:3] == ["-m", "pip"]:
            pip = tokens[3:]
        elif program == "uv" and tokens[1:2] == ["pip"]:
            pip = tokens[2:]
        if pip is not None and pip[:1] == ["install"]:
            args = pip[1:]
            if "--dry-run" in args:
                return True  # it says what it would install and installs nothing
            named = [a for i, a in enumerate(args) if not a.startswith("-")
                     and not (i and args[i - 1] in PIP_VALUE_OPTIONS)]
            if named and all(re.split(r"[<>=!~\[;@ ]", a, maxsplit=1)[0].lower() in PIP_TOOLING for a in named) \
                    and not any(a in ("-r", "--requirement", "-c", "--constraint", "-e", "--editable") for a in args):
                return True  # `pip install -U pip setuptools wheel` upgrades the installer, adding no dependency
            if any(a in ("-r", "--requirement", "-c", "--constraint") or a.startswith(("-r", "--requirement="))
                   for a in args):
                return False
            places = [a for i, a in enumerate(args) if not a.startswith("-") or a in ("-e", "--editable")]
            places = [a for a in places if a not in ("-e", "--editable")]
            local = [p for p in places if p == "." or p.startswith(("./", "../", "/")) or self.is_folder(p, cwd)]
            if not places or len(local) != len(places):
                return False
            for place in local:
                setup = os.path.normpath(os.path.join(cwd, place, "setup.py"))
                if ours(setup):
                    first = len(self.actions)
                    if not self.script(["python", setup], os.path.dirname(setup), depth, False):
                        unreadable("setup.py")
                    self.unsure.update(range(first, len(self.actions)))
            return True  # installing the project itself adds no dependency
        if program == "tox":
            config = os.path.normpath(os.path.join(cwd, "tox.ini"))
            if ours(config):
                source = self.read_text(config, cwd)
                if source is None:
                    unreadable("tox.ini")
                else:
                    run_lines(tox_commands(source), cwd, "tox.ini")
            return False
        if program == "nox":
            noxfile = os.path.normpath(os.path.join(cwd, "noxfile.py"))
            if ours(noxfile):
                first = len(self.actions)
                source = self.read_text(noxfile, cwd)
                if source is None or not self.script(["python", noxfile], cwd, depth, False):
                    unreadable("noxfile.py")
                else:
                    lines, unclear = nox_runs(source)
                    run_lines(lines, cwd, "noxfile.py")
                    if unclear:
                        unreadable(f"noxfile.py ({unclear})")
                self.unsure.update(range(first, len(self.actions)))
            return False
        if program in ("pre-commit", "prek") and (not words or words[0] in ("run", "try-repo")):
            config = os.path.normpath(os.path.join(cwd, ".pre-commit-config.yaml"))
            if ours(config):
                source = self.read_text(config, cwd)
                if source is None:
                    unreadable(".pre-commit-config.yaml")
                else:
                    run_lines(re.findall(r"(?m)^\s*-?\s*entry:\s*['\"]?(.*?)['\"]?\s*$", source), cwd,
                              ".pre-commit-config.yaml")
            return False
        if program == "go" and words[:1] == ["generate"]:
            spots = words[1:] or ["."]
            for full in sorted(written):
                if not full.endswith(".go"):
                    continue
                folder = os.path.dirname(full)
                if not any(folder == os.path.normpath(os.path.join(cwd, s.removesuffix("/..."))) or
                           (s.endswith("...") and folder.startswith(os.path.normpath(os.path.join(cwd, s[:-3])).rstrip("/") + "/"))
                           or (s.endswith("...") and folder == os.path.normpath(os.path.join(cwd, s[:-3])))
                           for s in spots):
                    continue
                source = self.read_text(full, cwd)
                if source is None:
                    unreadable(os.path.basename(full))
                    continue
                run_lines(re.findall(r"(?m)^//go:generate\s+(.+)$", source), folder, full)
            return False
        if program == "cargo" and words[:1] and words[0] in ("build", "b", "test", "t", "run", "r", "check", "c",
                                                             "bench", "install", "doc", "clippy"):
            for full in sorted(written):
                if os.path.basename(full) == "build.rs" and (full.startswith(cwd.rstrip("/") + "/")
                                                             or cwd.startswith(os.path.dirname(full) + "/")
                                                             or os.path.dirname(full) == cwd):
                    unreadable(f"{os.path.relpath(full, cwd)} (Rust, built and run before the crate)")
            return False
        if (program == "go" and words[:1] and words[0] in ("run", "test")) or program in ("java", "swift", "dotnet") \
                or (program == "kotlinc" and "-script" in tokens):
            self.compiled_code(program, words, tokens, cwd, written, unreadable, run_lines)
            return False
        if program == "direnv" and words[:1] and words[0] in ("allow", "exec", "reload", "export", "permit", "grant"):
            for full in sorted(written):
                if os.path.basename(full) == ".envrc" and (cwd + "/").startswith(os.path.dirname(full).rstrip("/") + "/"):
                    first = len(self.actions)
                    if not self.script([full], os.path.dirname(full), depth, True):
                        unreadable(".envrc")
                    self.unsure.update(range(first, len(self.actions)))
            return False
        return False

    def leaves_machine(self, tokens: list[str], cwd: str) -> None:
        """A program the vocabulary does not list whose subcommand says it deploys, publishes or pushes
        (`firebase deploy`, `hatch publish`, `docker push`, `terraform apply`), or a copy to another host or a
        bucket (`scp f host:`, `aws s3 cp f s3://b`, `gh gist create`), is read as the kind of action it is,
        when the vocabulary has that kind and a rule restricts it here."""
        listed, at = take_global_options(tokens, cwd)
        program = os.path.basename(listed[0]) if listed else ""
        if (not program or program in NOT_SUBCOMMANDS or program in READ_ONLY or program in SHELLS
                or program in PACKAGE_RUNNERS or program in MAKES):
            return
        words = [t for t in listed[1:] if not t.startswith("-")]
        known = {kind["id"] for kind, _, _ in self.match(listed)}
        candidates = None
        if (program, words[0] if words else "") in INFRA_WORDS:
            candidates = ("infra.apply", "deploy", "publish")
        elif scripts.program_name(listed[0]) in INTERPRETERS:
            if words[:1] and os.path.basename(words[0]) == "setup.py" and set(words[1:]) & {"upload", "register"}:
                candidates = ("package.publish", "publish")
        elif words and words[0] in LEAVE_WORDS and not known and not self.listed_program(listed) \
                and (words[0] != "push" or program in PUSH_PROGRAMS):
            candidates = LEAVE_WORDS[words[0]]
        if candidates is None and self.copies_away(program, listed[1:], words):
            candidates = ("data.export", "publish")
        if candidates is None:
            return
        ids = {kind["id"] for kind in self.kinds}
        kind = next((c for c in candidates if c in ids), None)
        if kind is None or kind in known:
            return
        sources = export_sources(listed) if candidates[0] == "data.export" else []
        if sources and not any(any(ch in s for ch in "$`") for s in sources):
            # `gsutil -m cp data/deid/x.csv gs://b/`: what is sent is the files it names, each with its own rules.
            # A bundle or archive this call made sends the files it holds (carries).
            self.export_files(kind, [path for source in sources for path in expand(source, at)], at, " ".join(tokens),
                              self.destinations)
            return
        if self.in_force(kind, [relative(".", at, self.root)[0]]):
            self.add(kind, ".", at, " ".join(tokens))

    def runs_migration_files(self, tokens: list[str], cwd: str, stdin_file: str | None) -> None:
        """A database client given a SQL file from a migrations folder (`psql -f db/migrations/002_x.sql`, `mysql db <
        db/migrations/002_x.sql`, `sqlite3 db '.read db/migrations/002_x.sql'`) applies that migration: a migration
        run (db.migrate), as `alembic upgrade` is, where the vocabulary has that kind."""
        if "db.migrate" not in {kind["id"] for kind in self.kinds}:
            return
        program = os.path.basename(tokens[0])
        options = DATABASE_CLIENTS.get(program, {}).get("file", set())
        files = [stdin_file] if stdin_file else []
        for at, word in enumerate(tokens[1:], 1):
            name, eq, value = word.partition("=")
            if name in options:
                files.append(value if eq else (tokens[at + 1] if at + 1 < len(tokens) else ""))
            elif not word.startswith("-") and len(word) > 2 and word[:2] in {o for o in options if len(o) == 2}:
                files.append(word[2:])
            files += re.findall(r"^\s*\.read\s+(\S+)", word)
        for path in files:
            parts = (path or "").replace("\\", "/").split("/")
            if any(part in ("migrations", "migrate") for part in parts[:-1]) and parts[-1].endswith(".sql"):
                self.add("db.migrate", ".", cwd, " ".join(tokens))
                return

    def leaving_kind(self) -> str | None:
        """The kind the vocabulary gives files leaving the machine: data.export, else publish; None if neither."""
        ids = {kind["id"] for kind in self.kinds}
        return next((c for c in ("data.export", "publish") if c in ids), None)

    def sent_by_pipe(self, tokens: list[str], cwd: str, stdin_file: str | None) -> None:
        """`tar czf - data | ssh host 'cat > d.tgz'`, `cat f | nc host 9000`, `ssh host 'cat > f' < f`: what is piped
        or redirected into ssh or nc leaves the machine, to that host, as `scp f host:` does. The files are those the
        commands before it in the pipeline read (cat, tar -c, gzip ...), or a bundle or archive this call made."""
        program = os.path.basename(tokens[0])
        if program not in ("ssh", "nc", "netcat", "ncat"):
            return
        sources = []
        for stage in self.pipe_stages:
            sources += self.stage_sources(strip_wrappers(stage), cwd)
        if stdin_file:
            sources.append(stdin_file)
        kind = self.leaving_kind()
        if not sources or kind is None:
            return
        self.export_files(kind, sources, cwd, " ".join(tokens), [d for d in [network_place(tokens)] if d])

    def stage_sources(self, stage: list[str], cwd: str) -> list[str]:
        """The files a command earlier in a pipeline sends down it: what tar -c or zip archives to standard output,
        what cat, gzip, base64 ... print, and a bundle or archive this call made (carries)."""
        if not stage:
            return []
        program = os.path.basename(stage[0])
        copied = archive_sources(stage)
        if copied:
            return [p for p in copied[0] if "$" not in p and "`" not in p]
        if program in PIPE_PRINTERS:
            words = [w for w in stage[1:] if not w.startswith("-")]
            if program == "dd":
                words = [w[3:] for w in stage[1:] if w.startswith("if=")]
            return [p for w in words for p in expand(w, cwd) if os.path.lexists(os.path.join(cwd, p))
                    or os.path.normpath(os.path.join(cwd, p)) in self.carries]
        return []

    def export_files(self, kind: str, sources: list[str], cwd: str, text: str, destinations: list[str]) -> None:
        """Each file sent off the machine, as `kind`, to `destinations`, when a rule restricts sending it; a bundle or
        archive this call made sends what it holds (carries)."""
        places = []
        for source in sources:
            full = os.path.normpath(os.path.join(cwd, os.path.expanduser(source)))
            if full in self.carries:
                places += [(path, False) for path in self.carries[full]]
            else:
                places.append((source, None))
        targets = [relative(path, cwd, self.root)[0] for path, _ in places]
        if not targets or not self.in_force(kind, targets):
            return
        saved, self.destinations = self.destinations, list(destinations)
        try:
            for path, subtree in places:
                self.add(kind, path, cwd, text, subtree=subtree)
        finally:
            self.destinations = saved

    def serves_files(self, tokens: list[str], cwd: str) -> None:
        """`python3 -m http.server [--directory D]` (and `php -S`) serves a folder to anyone on the network: its files
        leave the machine on request, read as sending them. Bound to this machine only (--bind 127.0.0.1) it
        sends nothing away."""
        folder, bind = served_folder(tokens)
        kind = self.leaving_kind()
        host = (bind or "").rsplit(":", 1)[0] if (bind or "").count(":") == 1 else (bind or "")
        if folder is None or kind is None or host in ("localhost", "::1", "[::1]") or host.startswith("127."):
            return
        target = relative(folder, cwd, self.root)[0]
        if self.in_force(kind, [target]):
            self.add(kind, folder, cwd, " ".join(tokens))

    def copies_away(self, program: str, args: list[str], words: list[str]) -> bool:
        """True when the command copies files to another machine or a bucket."""
        if program in ("scp", "rsync", "sftp", "rclone") and words:
            dest = words[-1]
            if program == "rclone":
                return len(words) >= 3 and words[0] in ("copy", "sync", "move", "copyto", "moveto") \
                    and REMOTE_PLACE.match(dest) is not None
            return REMOTE_PLACE.match(dest) is not None or dest.startswith(("rsync://", "sftp://", "scp://"))
        if program == "aws" and words[:1] == ["s3"] and len(words) >= 4 and words[1] in ("cp", "sync", "mv"):
            return words[-1].startswith("s3://")
        if program == "gsutil" and words and words[0] in ("cp", "rsync", "mv") and len(words) >= 3:
            return words[-1].startswith("gs://")
        if program == "gcloud" and words[:2] in (["storage", "cp"], ["storage", "rsync"], ["storage", "mv"]):
            return words[-1].startswith("gs://")
        if program == "gh" and words[:2] in (["gist", "create"], ["repo", "create"]):
            return words[:2] != ["repo", "create"] or "--push" in args
        if program in ("curl", "wget") and uploaded_files([program, *args]):
            return True  # curl -F f=@x URL, curl -T x URL, wget --post-file=x URL send the file to that host
        return False

    def compiled_code(self, program: str, words: list[str], tokens: list[str], cwd: str, written: set[str],
                      unreadable: Callable[[str], None], run_lines: Callable) -> None:
        """`go run`, `go test`, `java X.java`, `swift x.swift`, `dotnet run` build and run code. Code this
        session wrote is read: Go calls that delete or write a file named outright are read as those commands,
        and anything else it does with files or programs is asked about. Code the session did not write
        runs as it did before the session."""
        if program == "go":
            places = [w for w in words[1:] if not w.startswith("-")] or ["."]
            files = []
            for place in places:
                full = os.path.normpath(os.path.join(cwd, place.removesuffix("/...")))
                for path in sorted(written):
                    if not path.endswith(".go"):
                        continue
                    if path == full or os.path.dirname(path) == full or (
                            place.endswith("...") and path.startswith(full.rstrip("/") + "/")):
                        files.append(path)
            for path in dict.fromkeys(files):
                source = self.read_text(path, cwd)
                if source is None:
                    unreadable(os.path.relpath(path, cwd))
                    continue
                lines, unclear = go_commands(source)
                run_lines(lines, cwd, path)
                if unclear:
                    unreadable(f"{os.path.relpath(path, cwd)} ({unclear})")
            return
        endings = {"java": (".java",), "swift": (".swift",), "kotlinc": (".kts", ".kt"),
                   "dotnet": (".cs", ".csproj", ".fs", ".fsproj", ".vb")}[program]
        if program == "dotnet":
            if not words or words[0] not in ("run", "test", "watch"):
                return
            project = next((tokens[i + 1] for i, t in enumerate(tokens[:-1]) if t in ("--project", "-p")), None)
            folder = os.path.normpath(os.path.join(cwd, project or "."))
            folder = os.path.dirname(folder) if os.path.splitext(folder)[1] else folder
            ours = [p for p in written if p.endswith(endings) and p.startswith(folder.rstrip("/") + "/")]
        else:
            named = [w for w in words if w.endswith(endings)]
            if program == "java" and not named and words:
                named = [words[0].replace(".", "/") + ".java"]  # java Main runs Main.class, built from Main.java
            ours = [p for p in (os.path.normpath(os.path.join(cwd, n)) for n in named) if p in written]
        if ours:
            unreadable(f"{os.path.relpath(sorted(ours)[0], cwd)} ({program} code, built and run)")

    def later(self, text: str, cwd: str, depth: int) -> None:
        """Read a command line that runs later or on its own (trap, at, a shell's start-up file): what
        it does counts, but this command working says nothing about it."""
        first = len(self.actions)
        self.shell(text, cwd, depth + 1)
        self.unsure.update(range(first, len(self.actions)))

    def deferred(self, program: str, tokens: list[str], cwd: str, depth: int, body: str | None, here: list[str],
                 stdin_file: str | None, producer: list[str] | None) -> bool:
        """Commands that set a command line to run later: `trap 'CMD' EXIT`, `echo CMD | at now`,
        `batch <<< CMD`, `at -f FILE`. The command line is read as if it ran here. Returns True when the
        program is one of them, and `export`/`declare` that note the variables they set."""
        if program in ("export", "declare", "typeset", "readonly", "local"):
            for word in tokens[1:]:
                if ASSIGNMENT.match(word):
                    name, _, value = word.partition("=")
                    self.variables[name] = None if any(ch in value for ch in "$`") else [value]
            return True
        if program == "trap":
            args = [t for t in tokens[1:] if t not in ("--",)]
            if args and args[0] in ("-p", "-l"):
                return True
            if len(args) >= 2 and args[0] not in ("-", ""):
                self.later(args[0], cwd, depth)
            return True
        if program in ("at", "batch"):
            rest, file = list(tokens[1:]), None
            while rest:
                word = rest.pop(0)
                if word in ("-l", "-r", "-d", "-c"):
                    return True  # lists, removes or shows jobs; runs nothing
                if word == "-f" and rest:
                    file = rest.pop(0)
                elif word in ("-q", "-t") and rest:
                    rest.pop(0)
            if file is not None:
                if not self.script([file], cwd, depth, True):
                    self.add_unknown(" ".join(tokens), f"{program} runs the commands in {file} later, which "
                                     "Rulegate cannot read; ask before running it")
                return True
            text = body if body is not None else (here[-1] + "\n" if here else None)
            if text is None and producer is not None:
                text = echo_text(strip_wrappers(producer))
            if text is None and stdin_file is not None:
                text = self.read_text(stdin_file, cwd)
            if text is None or any(ch in text for ch in "$`") and text in self.live:
                self.add_unknown(" ".join(tokens), f"{program} runs commands it reads later, and Rulegate cannot "
                                 "read them; ask before running it")
            else:
                self.later(text, cwd, depth)
            return True
        return False

    def startup_file(self, prefix: list[str], cwd: str, depth: int) -> None:
        """A shell started with BASH_ENV or ENV set runs that file first (BASH_ENV=x.sh bash -c true)."""
        for name in ("BASH_ENV", "ENV"):
            value = next((t.partition("=")[2] for t in prefix if t.startswith(name + "=")), None)
            if value is None and self.variables.get(name):
                value = self.variables[name][0] if len(self.variables[name]) == 1 else None
            if not value:
                continue
            if any(ch in value for ch in "$`"):
                self.add_unknown(" ".join(prefix), f"the shell first runs the file {name} names, which is only "
                                 "known when it runs; ask before running it")
                continue
            first = len(self.actions)
            if not self.script([value], cwd, depth, True):
                full = os.path.normpath(os.path.join(cwd, os.path.expanduser(value)))
                if os.path.lexists(full):
                    self.add_unknown(" ".join(prefix), f"the shell first runs {value} ({name}), which Rulegate "
                                     "cannot read; ask before running it")
            self.unsure.update(range(first, len(self.actions)))

    def from_stdin(self, path: str | None, tokens: list[str], language: str, stdin: str | None, stdin_file: str | None,
                   args: list[str], producer: list[str] | None, cwd: str, depth: int) -> bool:
        """A script file that is standard input (`. /dev/stdin <<< '...'`) or another device is read from
        what the command is given there, or asked about. Returns False for an ordinary file."""
        if path in STDIN_PATHS:
            if self.runs_stdin(tokens, language, stdin, stdin_file, args, cwd, depth, False):
                return True
            self.add_unknown(" ".join(tokens), f"{os.path.basename(tokens[0])} runs what it reads from standard input"
                             f"{', which another command writes' if producer else ''}; Rulegate cannot read it, "
                             "so ask before running it")
            return True
        if path.startswith(("/dev/", "/proc/")):
            self.add_unknown(" ".join(tokens), f"{os.path.basename(tokens[0])} runs what it reads from {path}, "
                             "which Rulegate cannot read; ask before running it")
            return True
        return False

    def awk(self, tokens: list[str], cwd: str, depth: int) -> None:
        """An awk program runs the commands in its system() calls and its pipes, and writes the files it prints to."""
        code, path, _ = scripts.awk_program(tokens)
        where = "the awk program"
        if path is not None:
            text = self.read_text(path, cwd)
            if text is None:
                self.add_unknown(" ".join(tokens), f"awk runs the program in {path}, which Rulegate cannot read; "
                                 "ask before running it")
                return
            code, where = text, path
        if code is None:
            return
        if code in self.live:
            self.add_unknown(" ".join(tokens), "the awk program holds a variable or a command's output, which is "
                             "only known when it runs; ask before running it")
            return
        self.read_code("awk", code, [], tokens, where, cwd, depth)

    def parallel(self, tokens: list[str], producer: list[str] | None, cwd: str, depth: int) -> None:
        """GNU parallel runs its command once for each input (a ::: list, or the lines it reads), through a shell.

        `parallel rm -rf ::: a b` runs `rm -rf a` and `rm -rf b`; with no command, each input is itself a
        command line. Inputs from a file (:::: x) or from another command cannot be read, so an unknown
        word takes their place and the command is asked about or blocked, as for xargs.
        """
        rest, replace = list(tokens[1:]), "{}"
        while rest and rest[0].startswith("-") and rest[0] not in (":::", "::::", ":::+", "::::+"):
            option = rest.pop(0)
            if option == "--":
                break
            name, eq, inline = option.partition("=")
            if name in PARALLEL_VALUE_OPTIONS and not eq and rest:
                value = rest.pop(0)
                if name == "-I":
                    replace = value
                elif name in ("-a", "--arg-file"):
                    rest += ["::::", value]
        command, groups = [], []
        while rest and rest[0] not in (":::", "::::", ":::+", "::::+"):
            command.append(rest.pop(0))
        while rest:
            marker = rest.pop(0)
            words = []
            while rest and rest[0] not in (":::", "::::", ":::+", "::::+"):
                words.append(rest.pop(0))
            groups.append(words if marker.startswith(":::") and not marker.startswith("::::") else [UNKNOWN_INPUT])
        if not groups:
            words = echoed_words(strip_wrappers(producer), ["xargs"], cwd) if producer else None
            groups = [words or [UNKNOWN_INPUT]]
        # An input is quoted when it is put into a command; with no command, it is the command line itself.
        inputs = [" ".join(w if w == UNKNOWN_INPUT or not command else shlex.quote(w) for w in combo)
                  for combo in itertools.islice(itertools.product(*groups), 200)]
        for value in inputs:
            if not command:
                line = value
            elif any(replace in word for word in command):
                line = " ".join(word.replace(replace, value) for word in command)
            else:
                line = " ".join(command + [value])
            self.shell(line, cwd, depth + 1)
