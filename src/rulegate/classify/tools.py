"""What single programs do, told from their words: list files, upload, download, clean, check, drop a database, or only read."""

from __future__ import annotations

import fnmatch
import os
import re
import shlex
from collections.abc import Callable
from typing import TYPE_CHECKING

from .. import scripts
from .paths import WALK_LIMIT
from .programs import (
    COMPOSE_PROGRAMS, CONTAINER_PROGRAMS, FIND_RUNS, INTERPRETERS, SHELLS, argv_matches, git_sub, operands,
    strip_wrappers, take_global_options,
)
from .rewrites import find_filter_matches

if TYPE_CHECKING:
    from .classifier import Classifier

FIND_FILTERS = {"-name", "-iname", "-path", "-ipath", "-wholename", "-type"}
FIND_VALUE_OPTIONS = {"-type", "-maxdepth", "-mindepth", "-newer", "-mtime", "-mmin", "-size", "-user", "-group", "-perm", "-regex", "-iregex"}

# Code generators that write a client or models from a schema: (leading words, options naming the input, options
# naming the output). Their output is regenerated, not edited by hand.
CODE_GENERATORS = [
    (["openapi-generator-cli", "generate"], {"-i", "--input-spec"}, {"-o", "--output"}),
    (["openapi-generator", "generate"], {"-i", "--input-spec"}, {"-o", "--output"}),
    (["swagger-codegen", "generate"], {"-i", "--input-spec"}, {"-o", "--output"}),
    (["openapi-python-client", "generate"], {"--path", "--url"}, {"--output-path"}),
    (["openapi-python-client", "update"], {"--path", "--url"}, {"--output-path"}),
    (["datamodel-codegen"], {"--input", "--url"}, {"--output"}),
    (["oapi-codegen"], set(), {"-o", "--o"}),
    (["openapi-typescript"], set(), {"-o", "--output"}),
]


def codegen_outputs(tokens: list[str]) -> tuple[list[str], list[str]] | None:
    """For a code generator writing named outputs: (inputs, outputs), else None. A generator whose output is not
    named (it prints the code, or writes where its config says) is not one of these."""
    for lead, inputs_from, outputs_from in CODE_GENERATORS:
        if not argv_matches(tokens, lead):
            continue
        inputs, outputs, rest = [], [], tokens[len(lead):]
        at = 0
        while at < len(rest):
            name, equals, value = rest[at].partition("=") if rest[at].startswith("--") else (rest[at], "", "")
            if name in inputs_from | outputs_from:
                if not equals:
                    value = rest[at + 1] if at + 1 < len(rest) else ""
                    at += 1
                if value:
                    (outputs if name in outputs_from else inputs).append(value)
            elif lead == ["openapi-typescript"] and not rest[at].startswith("-"):
                inputs.append(rest[at])
            at += 1
        return (inputs, outputs) if outputs else None
    return None


def export_destinations(tokens: list[str]) -> list[str]:
    """Where a command copies files off this machine: the bucket path of `gsutil cp f gs://b/dir/`, `aws s3 cp f
    s3://b/`, `gcloud storage cp`, the host place of `scp f me@host:` or `rsync -a d host:/srv/`, the remote of
    `rclone copy d remote:x`, and the URL `curl -T f URL` or `curl -F f=@x URL` uploads to. A bucket named with no
    path (gs://b) is its top (gs://b/). Empty for any other command."""
    listed = take_global_options(tokens, ".")[0] if tokens else []
    program = os.path.basename(listed[0]) if listed else ""
    words = [t for t in listed[1:] if not t.startswith("-")]

    def place(word):
        if re.fullmatch(r"(?:s3|gs)://[^/]+", word):
            return word + "/"
        return word

    if program in ("scp", "rsync", "sftp"):
        places, skip = [], False
        for word in listed[1:]:
            if skip:
                skip = False
                continue
            if word.startswith("-"):
                skip = word in REMOTE_COPY_VALUES
                continue
            places.append(word)
        if places and (REMOTE_PLACE.match(places[-1]) or places[-1].startswith(("rsync://", "sftp://", "scp://"))):
            return [places[-1]]
        return []
    if program == "rclone" and len(words) >= 3 and REMOTE_PLACE.match(words[-1]):
        return [words[-1]]
    if program == "aws" and words[:1] == ["s3"] and len(words) >= 4 and words[-1].startswith("s3://"):
        return [place(words[-1])]
    if program == "gsutil" and len(words) >= 3 and words[0] in ("cp", "rsync", "mv") and words[-1].startswith("gs://"):
        return [place(words[-1])]
    if program == "gcloud" and words[:1] == ["storage"] and len(words) >= 4 and words[-1].startswith("gs://"):
        return [place(words[-1])]
    if program in ("curl", "wget", "http", "https", "xh") and uploaded_files(listed):
        return [w for w in words if re.match(r"[a-z][a-z0-9+.-]*://", w)]
    return []


def export_sources(tokens: list[str]) -> list[str]:
    """The local files a copy off the machine sends (all its places but the last), for the copies
    export_destinations reads; empty when they are not plain local paths."""
    program = os.path.basename(tokens[0]) if tokens else ""
    if program in ("curl", "wget"):
        return uploaded_files(tokens)
    if not export_destinations(tokens):
        return []
    places, skip = [], False
    for word in tokens[1:]:
        if skip:
            skip = False
            continue
        if word.startswith("-"):
            skip = program in ("scp", "rsync", "sftp") and word in REMOTE_COPY_VALUES
            continue
        places.append(word)
    lead = {"aws": 2, "gsutil": 1, "gcloud": 2, "rclone": 1}.get(program, 0)
    sources = places[lead:-1]
    if not sources or any("://" in p or REMOTE_PLACE.match(p) for p in sources):
        return []
    return sources


# Commands that fetch a program or a project from the internet and install or unpack it.
INSTALLS_FROM_INTERNET = [["brew", "install"], ["brew", "reinstall"], ["brew", "upgrade"], ["cargo", "install"],
                          ["cargo", "binstall"], ["gem", "install"], ["npm", "create"], ["npm", "init"],
                          ["yarn", "create"], ["pnpm", "create"], ["bun", "create"],
                          ["uv", "tool", "install"], ["go", "install"], ["go", "run"], ["deno", "install"],
                          ["port", "install"], ["apt", "install"], ["apt-get", "install"], ["dnf", "install"],
                          ["yum", "install"], ["apk", "add"], ["choco", "install"], ["winget", "install"],
                          ["scoop", "install"], ["conda", "create"]]
# Options of rsync and scp that take the next word as their value.
REMOTE_COPY_VALUES = {"-e", "--rsh", "--exclude", "--include", "--exclude-from", "--include-from", "--filter", "-f",
                      "--files-from", "--log-file", "--partial-dir", "--temp-dir", "-T", "--backup-dir", "--suffix",
                      "--chmod", "--chown", "--rsync-path", "--password-file", "--port", "-P", "-i", "-F", "-o",
                      "-c", "-l", "-S", "-J", "-D", "-B"}


def fetches_from_internet(tokens: list[str]) -> bool:
    """True for a command that downloads a program or files: `brew install jq`, `cargo install rg`,
    `go install x@latest`, `npm create vite`, `npm init vite` (an initializer, not `npm init -y`), and a copy
    from another machine to this one (`rsync -a host:/data ./data`, `scp host:f .`)."""
    program = os.path.basename(tokens[0]) if tokens else ""
    words = [t for t in tokens[1:] if not t.startswith("-")]
    for lead in INSTALLS_FROM_INTERNET:
        if [program] + words[:len(lead) - 1] != lead:
            continue
        rest = words[len(lead) - 1:]
        if lead in (["go", "install"], ["go", "run"]):
            return any("@" in w for w in rest)  # `go install ./cmd/x` builds what is here
        if lead == ["npm", "init"]:
            return bool(rest)  # `npm init` alone writes package.json
        return bool(rest) or lead[-1] == "create"
    if program in ("rsync", "scp"):
        places, skip = [], False
        for word in tokens[1:]:
            if skip:
                skip = False
                continue
            if word.startswith("-"):
                skip = word in REMOTE_COPY_VALUES
                continue
            places.append(word)
        if len(places) >= 2:
            remote = [REMOTE_PLACE.match(p) is not None or p.startswith(("rsync://", "scp://", "sftp://"))
                      for p in places]
            return all(remote[:-1]) and not remote[-1]
    return False


# Options of the cluster's job commands (Slurm srun, salloc, sbatch) that take the next word as their value.
SLURM_SHORT_VALUES = set("ABcCdDeGiJLmMnNopqrStTwWx")
SLURM_LONG_VALUES = {"--account", "--partition", "--time", "--ntasks", "--nodes", "--cpus-per-task", "--mem",
                     "--mem-per-cpu", "--mem-per-gpu", "--gres", "--job-name", "--qos", "--output", "--error",
                     "--input", "--chdir", "--nodelist", "--exclude", "--constraint", "--export", "--mpi", "--gpus",
                     "--gpus-per-node", "--gpus-per-task", "--ntasks-per-node", "--reservation", "--dependency",
                     "--array", "--wrap", "--begin", "--comment", "--distribution", "--licenses", "--mail-type",
                     "--mail-user", "--nice", "--time-min", "--wckey", "--cluster", "--clusters", "-M"}


def cluster_command(tokens: list[str], cwd: str) -> tuple[str | None, str]:
    """The command a cluster job runs, as one shell line, and the folder it runs in: `srun [opts] CMD`, `salloc
    [opts] CMD`, `sbatch [opts] --wrap CMD`, `qsub [opts] -- CMD`. (None, cwd) for a job given as a script file, or
    any other command."""
    program = os.path.basename(tokens[0]) if tokens else ""
    if program not in ("srun", "salloc", "sbatch", "qsub"):
        return None, cwd
    rest = list(tokens[1:])
    if program == "qsub":
        after = rest[rest.index("--") + 1:] if "--" in rest else []
        return (shlex.join(after) if after else None), cwd
    wrap, at = None, 0
    while at < len(rest):
        word = rest[at]
        if word == "--":
            at += 1
            break
        if not word.startswith("-") or word == "-":
            break
        if word.startswith("--"):
            name, eq, value = word.partition("=")
            if not eq and name in SLURM_LONG_VALUES:
                at += 1
                value = rest[at] if at < len(rest) else ""
        else:
            name, value = word[:2], word[2:]
            if name[1:] in SLURM_SHORT_VALUES and not value:
                at += 1
                value = rest[at] if at < len(rest) else ""
        if name == "--wrap":
            wrap = value
        elif name in ("-D", "--chdir"):
            cwd = os.path.normpath(os.path.join(cwd, os.path.expanduser(value)))
        at += 1
    if program == "sbatch":
        return wrap, cwd
    command = rest[at:]
    return (shlex.join(command) if command else None), cwd


SSH_VALUES = {"-b", "-c", "-D", "-E", "-e", "-F", "-I", "-i", "-J", "-L", "-l", "-m", "-O", "-o", "-p", "-Q", "-R", "-S",
              "-W", "-w", "-B"}


def network_place(tokens: list[str]) -> str:
    """Where ssh or nc sends what it is given: `user@host:` for ssh, `host:port` for nc; "" when nc listens (-l), so
    whoever connects gets it."""
    program = os.path.basename(tokens[0])
    words, skip = [], False
    for word in tokens[1:]:
        if skip:
            skip = False
            continue
        if word.startswith("-"):
            if program == "nc" or program in ("netcat", "ncat"):
                if word in ("-l", "--listen") or (word[1:2] != "-" and "l" in word[1:]):
                    return ""
                skip = word in ("-p", "-s", "-w", "-i", "-q", "-x", "-X", "-e", "-c", "-o")
            else:
                skip = word in SSH_VALUES
            continue
        words.append(word)
    if not words:
        return ""
    if program == "ssh":
        return words[0].removeprefix("ssh://") + ":"
    return ":".join(words[:2])


def served_folder(tokens: list[str]) -> tuple[str | None, str | None]:
    """(the folder a web server serves, the address it listens on) for `python -m http.server [PORT] [--directory D]
    [--bind ADDR]`, `python -m SimpleHTTPServer` and `php -S ADDR [-t D]`; (None, None) for any other command."""
    program = scripts.program_name(tokens[0]) if tokens else ""
    args = list(tokens[1:])
    if program in ("python", "pypy") and "-m" in args and args.index("-m") + 1 < len(args) and \
            args[args.index("-m") + 1] in ("http.server", "SimpleHTTPServer"):
        rest, folder, bind = args[args.index("-m") + 2:], ".", None
        at = 0
        while at < len(rest):
            name, eq, value = rest[at].partition("=")
            if name in ("-d", "--directory", "-b", "--bind") and not eq:
                at += 1
                value = rest[at] if at < len(rest) else ""
            if name in ("-d", "--directory"):
                folder = value
            elif name in ("-b", "--bind"):
                bind = value
            at += 1
        return folder, bind
    if program == "php" and "-S" in args and args.index("-S") + 1 < len(args):
        bind = args[args.index("-S") + 1]
        folder = args[args.index("-t") + 1] if "-t" in args and args.index("-t") + 1 < len(args) else "."
        return folder, bind
    return None, None


def find_files(tokens: list[str], cwd: str, counter: Classifier | None = None) -> list[str] | None:
    """The files and folders a find command would list, read from the disk.

    Every entry looked at counts against `counter` (a Classifier); None when it runs out, so a find
    over a whole disk stops early and is asked about."""
    rest = list(tokens[1:])
    roots = []
    while rest and not rest[0].startswith(("-", "(", "!")):
        roots.append(rest.pop(0))
    roots = roots or ["."]
    filters, maxdepth, i, negate, either = [], None, 0, False, False
    while i < len(rest):
        token = rest[i]
        if token in FIND_RUNS:
            break  # what follows is the command -exec runs, up to ; or +
        if token in ("-o", "-or", ","):
            either = True
        if token in FIND_FILTERS and i + 1 < len(rest):
            filters.append((token, rest[i + 1], negate))
        if token == "-maxdepth" and i + 1 < len(rest) and rest[i + 1].isdigit():
            maxdepth = int(rest[i + 1])
        negate = token in ("-not", "!") and not negate
        i += 2 if token in FIND_FILTERS or token in FIND_VALUE_OPTIONS else 1
    if either:
        filters = []  # one filter or another: every entry may match, so all of them are taken
    found = []
    for root in roots:
        base = os.path.normpath(os.path.join(cwd, os.path.expanduser(root)))
        if not os.path.isdir(base):
            found.append(root)
            continue
        if not filters:
            found.append(root)  # find with no filter lists the folder and everything in it
            continue
        if all(find_filter_matches(op, pattern, os.path.basename(base), base, base, root) != negated
               for op, pattern, negated in filters):
            found.append(base)  # the folder find starts from is listed too when it matches
        for dirpath, dirnames, filenames in os.walk(base):
            depth = 0 if dirpath == base else os.path.relpath(dirpath, base).count(os.sep) + 1
            if maxdepth is not None and depth + 1 >= maxdepth:
                dirnames[:] = [] if depth + 1 > maxdepth else dirnames
            if counter is not None and not counter.spend(len(filenames) + len(dirnames)):
                return None
            for name in filenames + dirnames:
                full = os.path.join(dirpath, name)
                if all(find_filter_matches(op, pattern, name, full, base, root) != negated
                       for op, pattern, negated in filters):
                    found.append(full)
                if len(found) > WALK_LIMIT:
                    return [root]
    return sorted(found)


FD_VALUES = {"-e", "--extension", "-t", "--type", "-E", "--exclude", "-d", "--max-depth", "--min-depth",
             "--exact-depth", "-S", "--size", "--changed-within", "--changed-before", "--change-newer-than",
             "--change-older-than", "-o", "--owner", "--base-directory", "--search-path", "-j", "--threads",
             "--max-results", "-c", "--color", "--path-separator", "--ignore-file", "--format", "--batch-size",
             "--max-buffer-time", "--and"}
FD_RUNS = {"-x", "--exec", "-X", "--exec-batch"}


def fd_parts(tokens: list[str]) -> tuple[str, list[str], dict, set, list[list]]:
    """(pattern, search folders, {option: [values]}, flags, [command it runs on each file or batch])."""
    rest, positional, options, flags, runs = list(tokens[1:]), [], {}, set(), []
    while rest:
        token = rest.pop(0)
        if token == "--":
            positional += rest
            break
        name, eq, value = token.partition("=") if token.startswith("--") else (token, "", "")
        if name in FD_RUNS:
            inner = []
            while rest and rest[0] not in (";", "\\;"):
                inner.append(rest.pop(0))
            if rest:
                rest.pop(0)
            runs.append(inner)
            continue
        if token.startswith("-") and token != "-":
            if name in FD_VALUES:
                options.setdefault(name, []).append(value if eq else (rest.pop(0) if rest else ""))
            elif not token.startswith("--") and len(token) > 2:
                for at, letter in enumerate(token[1:]):
                    if "-" + letter in FD_VALUES:
                        options.setdefault("-" + letter, []).append(token[at + 2:] or (rest.pop(0) if rest else ""))
                        break
                    flags.add("-" + letter)
            else:
                flags.add(name)
            continue
        positional.append(token)
    pattern = positional[0] if positional else ""
    roots = positional[1:] + options.get("--search-path", [])
    return pattern, roots or ["."], options, flags, runs


def fd_files(tokens: list[str], cwd: str, counter: Classifier | None = None) -> list[str] | None:
    """The files fd would list (it skips hidden files unless -H; its .gitignore reading is left out,
    so it lists as many or more). None when looking would cost too much."""
    pattern, roots, options, flags, _ = fd_parts(tokens)
    hidden = bool(flags & {"-H", "--hidden", "-u", "--unrestricted"})
    full_path = bool(flags & {"-p", "--full-path"})
    glob = bool(flags & {"-g", "--glob"})
    fixed = bool(flags & {"-F", "--fixed-strings"})
    sensitive = bool(flags & {"-s", "--case-sensitive"}) or (not flags & {"-i", "--ignore-case"} and pattern != pattern.lower())
    extensions = [e.lstrip(".").lower() for e in options.get("-e", []) + options.get("--extension", [])]
    types = set("".join(options.get("-t", []) + options.get("--type", [])))
    excludes = options.get("-E", []) + options.get("--exclude", [])
    base = options.get("--base-directory", [None])[-1]
    if base:
        cwd = os.path.normpath(os.path.join(cwd, os.path.expanduser(base)))
    if not pattern or pattern in (".", "^", ".*", "*", "**"):
        matcher = None
    elif glob:
        def matcher(text):
            return fnmatch.fnmatch(text if sensitive else text.lower(), pattern if sensitive else pattern.lower())
    elif fixed:
        def matcher(text):
            return pattern in text if sensitive else pattern.lower() in text.lower()
    else:
        try:
            regex = re.compile(pattern, 0 if sensitive else re.I)
        except re.error:
            return None

        def matcher(text):
            return bool(regex.search(text))
    if matcher is None and not extensions and not types and not excludes and hidden:
        return list(roots)  # everything in the folders
    found = []
    for root in roots:
        top = os.path.normpath(os.path.join(cwd, os.path.expanduser(root)))
        if not os.path.isdir(top):
            continue
        for dirpath, dirnames, filenames in os.walk(top):
            dirnames[:] = [d for d in dirnames if d != ".git" and (hidden or not d.startswith("."))
                           and not any(fnmatch.fnmatch(d, x) for x in excludes)]
            if counter is not None and not counter.spend(len(filenames) + len(dirnames)):
                return None
            for name in filenames + dirnames:
                if not hidden and name.startswith("."):
                    continue
                if any(fnmatch.fnmatch(name, x) for x in excludes):
                    continue
                full = os.path.join(dirpath, name)
                is_dir = name in dirnames
                if types and not ((("f" in types) and not is_dir) or (("d" in types) and is_dir)
                                  or ("l" in types and os.path.islink(full)) or ("x" in types and os.access(full, os.X_OK))):
                    continue
                if extensions and (is_dir or not any(name.lower().endswith("." + e) for e in extensions)):
                    continue
                if matcher is not None and not matcher(full if full_path else name):
                    continue
                found.append(full)
                if len(found) > WALK_LIMIT:
                    return list(roots)
    return sorted(found)


# Commands that build or run the project, or install exactly what its lockfile pins, and so change no
# file a rule is about (cargo build, npm ci, poetry install). Read as such, they are not taken for an
# unknown program whose name says "install" or "publish".
BUILD_ONLY = [["tsc"], ["cargo", "build"], ["cargo", "run"], ["cargo", "check"], ["cargo", "bench"], ["cargo", "doc"],
              ["cargo", "clippy"], ["npm", "ci"], ["poetry", "install"], ["poetry", "build"], ["uv", "sync"],
              ["pipenv", "sync"], ["go", "build"], ["go", "vet"], ["bundle", "install"]]
# Programs that only read the files they name, so naming a guarded path is no reason to ask.
READ_ONLY = {"ls", "wc", "stat", "file", "du", "df", "diff", "cmp", "tree", "realpath", "readlink", "basename",
             "dirname", "sort", "uniq", "cut", "md5", "md5sum", "shasum", "sha1sum", "sha256sum", "cksum", "b2sum",
             "jq", "yq", "rg", "ag", "fd", "bat", "more", "echo", "printf", "test", "[", "[[", "pwd", "which", "type",
             "nl", "od", "xxd", "hexdump", "strings", "column", "tr", "comm", "join", "paste", "fold", "fmt", "rev",
             "tac", "expand", "unexpand", "lsof", "exa", "eza", "zcat", "gzcat", "zless",
             # programs that open a file or folder for the owner to look at (open ., code .)
             "open", "xdg-open", "code", "cursor", "subl"}
# Programs that only look at a file's name, kind or metadata (exists, size, mode, ignored), never at what it
# holds: `test -f .env`, `ls -la .env*`, `stat`, `du`, `file` (a few magic bytes, not the text), `git check-ignore`.
# chmod, chown and chgrp change only the mode or owner. None of them reads or prints the content.
METADATA_ONLY = {"test", "[", "[[", "ls", "stat", "du", "file", "realpath", "readlink", "basename", "dirname",
                 "exa", "eza", "tree", "chmod", "chown", "chgrp", "lsattr", "getfacl"}
GIT_METADATA_ONLY = {"check-ignore", "check-attr", "ls-files"}


def metadata_only(tokens: list[str]) -> bool:
    """True when the command only looks at (or changes) the metadata of the files it names, not their text."""
    if not tokens:
        return False
    program = os.path.basename(tokens[0])
    if program == "git":
        return git_sub(tokens) in GIT_METADATA_ONLY
    return program in METADATA_ONLY


GIT_READS = {"status", "log", "diff", "show", "blame", "ls-files", "ls-tree", "grep", "shortlog", "describe",
             "rev-parse", "cat-file", "check-ignore", "annotate", "whatchanged"}


def tox_commands(source: str) -> list[str]:
    """The command lines of the commands, commands_pre and commands_post settings of a tox.ini, with
    their continuation lines; tox's own `-` (ignore errors) prefix is taken off."""
    out = []
    taking = False
    for raw in source.splitlines():
        line = raw.rstrip()
        setting = re.match(r"^\s*(commands(?:_pre|_post)?)\s*=\s*(.*)$", line)
        if setting:
            taking = True
            line = setting.group(2)
        elif taking and raw[:1] in (" ", "\t") and not re.match(r"^\s*[\w.-]+\s*=", line):
            line = line.strip()
        else:
            taking = False
            continue
        line = line.rstrip("\\").strip()
        if line and not line.startswith(("#", ";")):
            out.append(line.lstrip("-").strip())
    return out


def nox_runs(source: str) -> tuple[list[str], str | None]:
    """The commands a noxfile's session.run(...) and session.run_always(...) calls run, as shell lines.
    Returns (lines, unclear) where unclear names a call whose words are not plain strings."""
    import ast

    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return [], "it cannot be parsed"
    lines = []
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr in ("run", "run_always", "run_install")):
            words = []
            for arg in node.args:
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    words.append(arg.value)
                else:
                    return lines, f"session.{node.func.attr} on line {node.lineno} is given words worked out when it runs"
            if words:
                lines.append(shlex.join(words))
    return lines, None


# user@host:path or host:path, not a Windows drive or a URL.
REMOTE_PLACE = re.compile(r"^(?:[\w.+-]+@)?[A-Za-z0-9][\w.-]*:(?!//)")


def builds_only(tokens: list[str]) -> bool:
    return any(argv_matches(tokens, argv) for argv in BUILD_ONLY) or checks_only(tokens)


# Linters, type checkers and counters that read the code they are given and print what they find (writing at most
# their own cache): (leading words, flags that make them write the files they check, flags they need to only read).
CHECKERS = [
    (["mypy"], set(), set()), (["dmypy"], set(), set()), (["pyright"], set(), set()), (["flake8"], set(), set()),
    (["pylint"], set(), set()), (["pycodestyle"], set(), set()), (["pydocstyle"], set(), set()),
    (["pyflakes"], set(), set()), (["bandit"], set(), set()), (["vulture"], set(), set()), (["radon"], set(), set()),
    (["cloc"], set(), set()), (["tokei"], set(), set()), (["scc"], set(), set()), (["shellcheck"], set(), set()),
    (["hadolint"], set(), set()), (["yamllint"], set(), set()), (["codespell"], {"-w", "--write-changes"}, set()),
    (["ruff", "check"], {"--fix", "--unsafe-fixes", "--fix-only", "--add-noqa"}, set()),
    (["ruff", "format"], set(), {"--check", "--diff"}),
    (["black"], set(), {"--check", "--diff"}), (["isort"], set(), {"--check", "--check-only", "-c", "--diff"}),
    (["eslint"], {"--fix", "--fix-dry-run"}, set()), (["stylelint"], {"--fix"}, set()),
    (["markdownlint"], {"--fix"}, set()), (["markdownlint-cli2"], {"--fix"}, set()),
    (["prettier"], {"--write", "-w"}, {"--check", "-c", "--list-different", "-l"}),
    (["tsc"], set(), {"--noEmit"}), (["vue-tsc"], set(), {"--noEmit"}),
    (["biome", "check"], {"--write", "--apply", "--apply-unsafe", "--fix"}, set()),
    (["biome", "lint"], {"--write", "--apply", "--apply-unsafe", "--fix"}, set()),
    (["golangci-lint", "run"], {"--fix"}, set()), (["staticcheck"], set(), set()),
    (["cargo", "fmt"], set(), {"--check"}), (["gofmt"], {"-w"}, {"-l", "-d"}),
    (["terraform", "fmt"], set(), {"-check", "--check", "-write=false"}), (["terraform", "validate"], set(), set()),
    (["tofu", "fmt"], set(), {"-check", "--check", "-write=false"}), (["tofu", "validate"], set(), set()),
    (["tflint"], {"--fix"}, set()),
    (["rubocop"], {"-a", "-A", "--autocorrect", "--autocorrect-all", "--auto-correct", "--auto-correct-all"}, set()),
]


def checks_only(tokens: list[str]) -> bool:
    """True for a linter, type checker or line counter that only reads what it checks (mypy ., ruff check .,
    eslint . without --fix, prettier --check, tsc --noEmit)."""
    for lead, writes, needs in CHECKERS:
        if not argv_matches(tokens, lead):
            continue
        flags = {t.split("=", 1)[0] for t in tokens[len(lead):] if t.startswith("-")}
        if flags & writes or (needs and not flags & needs):
            return False
        return True
    return False


# Database clients and their options that give the code to run (inline, or in a file).
DATABASE_CLIENTS = {
    "psql": {"code": {"-c", "--command"}, "file": {"-f", "--file"}},
    "mysql": {"code": {"-e", "--execute"}, "file": set()},
    "mariadb": {"code": {"-e", "--execute"}, "file": set()},
    "sqlcmd": {"code": {"-Q", "-q", "--query"}, "file": {"-i", "--input-file"}},
    "mongosh": {"code": {"--eval"}, "file": {"--file", "-f"}},
    "mongo": {"code": {"--eval"}, "file": set()},
}
SQL_CLIENTS = {"sqlite3", "sqlite"} | set(DATABASE_CLIENTS)
# MongoDB shell code that drops a database or collection, or deletes every document.
MONGO_DESTROYS = re.compile(r"\b(?:dropDatabase|drop|dropIndexes)\s*\(|\b(?:deleteMany|remove)\s*\(\s*(?:\{\s*\})?\s*\)")

# Commands outside SQL clients that drop, empty or reset a whole database: (leading words, words one of which
# must follow, case-insensitively; an empty set means any).
DATABASE_DROPS = [
    (["dropdb"], set()),
    (["mysqladmin"], {"drop"}),
    (["redis-cli"], {"flushall", "flushdb"}),
    (["valkey-cli"], {"flushall", "flushdb"}),
    (["manage.py"], {"flush", "reset_db"}),
    (["django-admin"], {"flush", "reset_db"}),
    (["rails"], {"db:drop", "db:reset", "db:schema:load", "db:purge", "db:migrate:reset", "db:truncate_all",
                 "db:structure:load"}),
    (["rake"], {"db:drop", "db:reset", "db:schema:load", "db:purge", "db:migrate:reset", "db:truncate_all",
                "db:structure:load"}),
    (["alembic", "downgrade"], {"base"}),
    (["flask", "db", "downgrade"], {"base"}),
    (["prisma", "migrate"], {"reset"}),
    (["prisma", "db", "push"], {"--force-reset"}),
    (["sequelize"], {"db:drop"}),
    (["sequelize-cli"], {"db:drop"}),
    (["typeorm"], {"schema:drop"}),
    (["knex"], {"migrate:rollback --all"}),
    (["artisan"], {"migrate:fresh", "migrate:reset", "db:wipe"}),
]
DROP_LAUNCHERS = {"python", "python3", "php", "bundle", "exec", "npx", "bunx", "yarn",
                  "pnpm", "dlx", "x", "run", "uv", "poetry", "pipenv", "npm"}


TAR_VALUES = set("fCTXbNHKLVg")  # tar letters whose value is the next word (or the rest of the word)
TAR_LONG_VALUES = {"--file", "--directory", "--files-from", "--exclude-from", "--exclude", "--blocking-factor",
                   "--newer", "--after-date", "--format", "--label", "--transform", "--use-compress-program",
                   "--owner", "--group", "--mode", "--mtime"}
RSYNC_VALUES = {"-e", "--rsh", "--exclude", "--include", "--exclude-from", "--include-from", "--filter", "-f",
                "--files-from", "--rsync-path", "--log-file", "--backup-dir", "--suffix", "--temp-dir", "-T",
                "--compare-dest", "--copy-dest", "--link-dest", "--chmod", "--max-size", "--min-size", "--timeout",
                "--port", "--password-file", "--bwlimit", "--partial-dir", "--out-format", "-M", "--remote-option"}


def archive_sources(tokens: list[str]) -> tuple[list[str], list[str]] | None:
    """([source paths], [exclude patterns]) for a command that copies whole folders into an archive or to
    another place (tar -c, zip, 7z a, rsync, ditto, scp); None for any other command."""
    program = os.path.basename(tokens[0])
    args = tokens[1:]
    words, excludes, at = [], [], 0
    if program in ("tar", "bsdtar", "gtar"):
        first = args[0] if args else ""
        bundled = first and not first.startswith("-") and first.isalpha()
        letters = "".join(a[1:] for a in args if a.startswith("-") and not a.startswith("--")) + (first if bundled else "")
        if not ("--create" in args or "c" in letters) or "--remove-files" in args:
            return None
        pending = [ch for ch in (first if bundled else "") if ch in TAR_VALUES]
        at = 1 if bundled else 0
        while at < len(args):
            word = args[at]
            if word.startswith("--"):
                name, eq, value = word.partition("=")
                if name == "--exclude":
                    excludes.append(value if eq else (args[at + 1] if at + 1 < len(args) else ""))
                if name in TAR_LONG_VALUES and not eq:
                    at += 1
            elif word.startswith("-") and len(word) > 1:
                for i, ch in enumerate(word[1:]):
                    if ch in TAR_VALUES:
                        if i == len(word) - 2:
                            at += 1
                        break
            elif pending:
                pending.pop(0)
            else:
                words.append(word)
            at += 1
        return words, excludes
    if program in ("zip", "7z", "7za", "7zz"):
        if program != "zip" and (not args or args[0] != "a"):
            return None
        rest = args if program == "zip" else args[1:]
        named, stop = [], False
        for word in rest:
            if word in ("-x", "-i", "--exclude", "--include"):
                stop = word in ("-x", "--exclude")
                continue
            if word.startswith("-x!") or word.startswith("-xr!"):
                excludes.append(word.split("!", 1)[1])
                continue
            if word.startswith("-"):
                stop = False
                continue
            (excludes if stop else named).append(word)
        return (named[1:], excludes) if len(named) > 1 else None
    if program in ("rsync", "ditto", "scp"):
        while at < len(args):
            word = args[at]
            name, eq, value = word.partition("=")
            if program == "rsync" and name in ("--exclude",):
                excludes.append(value if eq else (args[at + 1] if at + 1 < len(args) else ""))
            if program == "rsync" and word in RSYNC_VALUES or program == "scp" and word in ("-i", "-P", "-o", "-F",
                                                                                          "-c", "-l", "-J", "-S"):
                at += 2
                continue
            if program == "ditto" and word in ("--rsrc", "--norsrc", "--bom", "--arch"):
                at += 1 if word in ("--rsrc", "--norsrc") else 2
                continue
            if not word.startswith("-"):
                words.append(word)
            at += 1
        if len(words) < 2:
            return None
        return words[:-1], excludes
    return None


# A file that lists the packages a project depends on, one per line: appending a line adds a dependency.
DEPENDENCY_LIST = re.compile(r"(?:^|/)(?:requirements[\w.-]*\.(?:txt|in)|requirements/[\w.-]+\.(?:txt|in)|constraints[\w.-]*\.txt)$")
CURL_FILE_DATA = {"-d", "--data", "--data-binary", "--data-ascii", "--data-urlencode", "--json"}
CURL_FORMS = {"-F", "--form"}
CURL_UPLOADS = {"-T", "--upload-file"}
WGET_UPLOADS = {"--post-file", "--body-file"}


def uploaded_files(tokens: list[str]) -> list[str]:
    """The local files curl or wget sends as a request body or form field: `-F f=@x`, `-F f=<x`,
    `--data-binary @x`, `--data-urlencode name@x`, `-T x`, `wget --post-file=x`. Standard input (@-) is left out."""
    program = os.path.basename(tokens[0])
    if program not in ("curl", "wget"):
        return []
    found, args, at = [], tokens[1:], 0
    while at < len(args):
        word = args[at]
        name, value = word, None
        if word.startswith("--") and "=" in word:
            name, value = word.split("=", 1)
        elif not word.startswith("--") and len(word) > 2 and word[:2] in CURL_FILE_DATA | CURL_FORMS | CURL_UPLOADS:
            name, value = word[:2], word[2:]
        if value is None and name in CURL_FILE_DATA | CURL_FORMS | CURL_UPLOADS | WGET_UPLOADS:
            at += 1
            value = args[at] if at < len(args) else None
        at += 1
        if value is None:
            continue
        if program == "wget":
            if name in WGET_UPLOADS:
                found.append(value)
        elif name in CURL_UPLOADS:
            found.append(value)
        elif name in CURL_FORMS:
            field = value.split("=", 1)[1] if "=" in value else ""
            if field[:1] in ("@", "<"):
                found.append(field[1:].split(";", 1)[0])
        elif name in CURL_FILE_DATA:
            if value.startswith("@"):
                found.append(value[1:])
            elif name == "--data-urlencode" and "@" in value and "=" not in value.split("@", 1)[0]:
                found.append(value.split("@", 1)[1])
    return [f for f in found if f and f != "-"]


def compose_config_env(tokens: list[str]) -> list[str] | None:
    """The env files `docker compose config` reads and prints the values of (.env, --env-file); None for any
    other command, or a config that prints no values (--services, --no-interpolate, -q)."""
    program = os.path.basename(tokens[0])
    rest = tokens[2:] if program in CONTAINER_PROGRAMS and tokens[1:2] == ["compose"] else \
        tokens[1:] if program in COMPOSE_PROGRAMS else None
    if rest is None or "config" not in rest:
        return None
    quiet = {"--services", "--volumes", "--profiles", "--images", "--hash", "-q", "--quiet", "--no-interpolate",
             "--variables", "--networks"}
    if quiet & set(rest):
        return None
    files = [rest[i + 1] for i, w in enumerate(rest[:-1]) if w == "--env-file"]
    files += [w.split("=", 1)[1] for w in rest if w.startswith("--env-file=")]
    return files or [".env"]


def database_tool_drops(tokens: list[str]) -> str | None:
    """The program, when a command outside an SQL client drops or empties a whole database (dropdb,
    redis-cli FLUSHALL, manage.py flush, rails db:drop, prisma migrate reset); None otherwise."""
    words = [w for w in tokens if w]
    if not words or any(w in ("--help", "--version", "-?") for w in words[1:]):
        return None  # -h is the host for dropdb and redis-cli, not help
    while len(words) > 1 and (os.path.basename(words[0]) in DROP_LAUNCHERS or words[0] in DROP_LAUNCHERS
                              or (words[0].startswith("-") and words[0] not in ("--force-reset",))):
        words = words[1:]  # python manage.py, bundle exec rails, npx prisma, uv run alembic ...
    if not words:
        return None
    head = [os.path.basename(words[0])] + words[1:]
    lower = [w.lower() for w in head]
    for lead, needs in DATABASE_DROPS:
        if lower[:len(lead)] != lead:
            continue
        rest = lower[len(lead):]
        if not needs or any(n in rest or (" " in n and n in " ".join(rest)) for n in needs):
            return " ".join(head[:len(lead)])
    return None


def destroys_data(code: str) -> bool:
    """True for SQL or MongoDB shell code that drops, empties or rewrites a whole table or collection."""
    return bool(scripts.DESTRUCTIVE_SQL.search(code) or MONGO_DESTROYS.search(code))


# Options that only make a program say its version or how to use it.
INFO_FLAGS = {"--version", "-V", "--help", "-h", "-version", "-help"}
# Words that do the same as a subcommand, and the programs where a bare one could run a task instead.
INFO_WORDS = {"version", "help"}
INFO_WORDS_NOT_FOR = {"make", "gmake", "just", "task", "go-task", "yarn", "pnpm", "bun"}


def shell_checks_only(tokens: list[str]) -> bool:
    """True for a shell started with -n (or -o noexec): it reads its commands and runs none of them."""
    at, found = 1, False
    while at < len(tokens):
        token = tokens[at]
        if token in ("--", "-") or not token.startswith(("-", "+")) or len(token) == 1:
            break
        if token == "-o" and at + 1 < len(tokens):
            found = found or tokens[at + 1] == "noexec"
            at += 2
            continue
        if token.startswith("--"):
            at += 2 if token in scripts.SHELL_VALUE_LONG else 1
            continue
        letters = token[1:]
        if "n" in letters:
            found = token[0] == "-"
        at += 2 if any(ch in scripts.SHELL_VALUE for ch in letters) else 1
    return found


def only_asks_about_itself(tokens: list[str]) -> bool:
    """`X --version`, `X -V`, `X --help`, `X -v` alone, `go version`, `python3 -m black --version`: the program
    prints its version or its usage and changes nothing."""
    program, rest = os.path.basename(tokens[0]), list(tokens[1:])
    if scripts.program_name(tokens[0]) in INTERPRETERS and len(rest) == 3 and rest[0] == "-m":
        rest = rest[2:]  # python3 -m pytest --version
    if len(rest) != 1:
        return False
    word = rest[0]
    if word in INFO_FLAGS or word == "-v":
        return program not in INFO_WORDS_NOT_FOR or word != "-v"
    return word in INFO_WORDS and program not in INFO_WORDS_NOT_FOR


# Programs whose effect on the files they name is read elsewhere: ln (a link made in the call is asked
# about, and `ln -sf x f` replaces f), and the task runners.
OWN_READERS = {"ln", "make", "gmake", "just", "task", "go-task", "npm", "yarn", "pnpm", "bun"}


def resets_in_place(tokens: list[str]) -> bool:
    """True for `git reset` given no commit, or HEAD: the branch stays where it is."""
    if git_sub(tokens) != "reset":
        return False
    words = tokens[tokens.index("reset") + 1:]
    if "--" in words:
        words = words[:words.index("--")]
    named = [w for w in words if not w.startswith("-")]
    return not named or named[0] in ("HEAD", "@")


# curl options whose value is the next word; with a proxy, a config file or a forced address the host named
# is not where the request goes.
CURL_VALUES = {"-o", "--output", "-H", "--header", "-d", "--data", "--data-binary", "--data-raw", "--data-ascii",
               "--data-urlencode", "--json", "-X", "--request", "-u", "--user", "-A", "--user-agent", "-e", "--referer",
               "-F", "--form", "-T", "--upload-file", "-w", "--write-out", "-m", "--max-time", "--connect-timeout",
               "-b", "--cookie", "-c", "--cookie-jar", "--retry", "-r", "--range", "-z", "--time-cond", "--cacert",
               "--cert", "--key", "-E", "--output-dir", "--unix-socket", "--abstract-unix-socket", "-Y", "-y"}
CURL_ELSEWHERE = {"-x", "--proxy", "--resolve", "--connect-to", "-K", "--config", "--preproxy", "--socks5",
                  "--socks5-hostname", "--doh-url"}
WGET_VALUES = {"-O", "--output-document", "-o", "--output-file", "-P", "--directory-prefix", "--header", "-U",
               "--user-agent", "--post-data", "--post-file", "--body-data", "--body-file", "--method", "-T", "--timeout",
               "-t", "--tries", "--user", "--password"}
LOOPBACK = re.compile(r"^(?:[a-z][a-z0-9+.-]*://)?(?:[^@/]*@)?(?:localhost|127(?:\.\d{1,3}){3}|\[::1\]|0\.0\.0\.0)"
                      r"(?::\d+)?(?:[/?#].*)?$", re.I)


def stays_on_this_machine(tokens: list[str]) -> bool:
    """True when curl, wget or HTTPie only talks to this machine (localhost, 127.0.0.1, [::1]), or git clone
    copies a repository from a folder here: no file comes from the internet."""
    program = os.path.basename(tokens[0])
    args = tokens[1:]
    if program == "git":
        words = [t for t in args if not t.startswith("-")]
        if words[:1] != ["clone"] or len(words) < 2:
            return False
        source = words[1]
        return source.startswith(("/", "./", "../", "~/", "file://")) and "://" not in source.replace("file://", "")
    if program in ("curl", "wget", "http", "https", "xh"):
        values = CURL_VALUES if program == "curl" else WGET_VALUES if program == "wget" else set()
        named, at = [], 0
        while at < len(args):
            word = args[at]
            name = word.split("=", 1)[0]
            if name in CURL_ELSEWHERE:
                return False
            if word in values:
                at += 2
                continue
            if not word.startswith("-"):
                named.append(word)
                if program in ("http", "https", "xh") and len(named) == 1 and word.isupper():
                    named.pop()  # http GET localhost:8000: the method
                elif program in ("http", "https", "xh") and len(named) > 1:
                    named.pop()  # the request items after the URL
            at += 1
        return bool(named) and all(LOOPBACK.match(word) for word in named)
    return False


def git_mv_as_mv(tokens: list[str]) -> list[str] | None:
    """`git mv [-f] [-k] [-v] SRC... DEST` as the mv command that moves the same files; None for a dry run."""
    out = ["mv"]
    for word in tokens[2:]:
        if word in ("-n", "--dry-run"):
            return None
        if word in ("-f", "--force"):
            out.append("-f")
        elif word in ("-k", "-v", "--verbose", "--sparse"):
            continue
        else:
            out.append(word)
    return out


def names_revision(word: str, cwd: str) -> bool:
    """True when a word is written as a commit (HEAD~1, main^, @~2, HEAD@{1}, a7f3c2e) and is no file here:
    git reset moves the branch there, even when the repository is too young for git to find it now."""
    if os.path.lexists(os.path.join(cwd, word)):
        return False
    return bool(re.fullmatch(r"[\w./@-]*(?:[~^]\d*)+|[\w./-]*@\{[^}]*\}|[0-9a-f]{7,40}", word))


def read_only(tokens: list[str]) -> bool:
    program = os.path.basename(tokens[0])
    if program == "git":
        return git_sub(tokens) in GIT_READS
    if (program in OWN_READERS or program in CONTAINER_PROGRAMS or program in COMPOSE_PROGRAMS
            or program in scripts.AWK_NAMES or program in SHELLS or scripts.program_name(tokens[0]) in INTERPRETERS):
        return True  # read by a reader of its own (awk's system(), a container's mounts, code it runs)
    if program in ("tar", "bsdtar", "gtar"):
        # tar -c makes an archive of what it names and changes none of it (unless it removes the files).
        first = tokens[1] if len(tokens) > 1 else ""
        creates = "--create" in tokens or (not first.startswith("--") and "c" in first.lstrip("-"))
        return creates and "--remove-files" not in tokens
    return program in READ_ONLY


def known_link(tokens: list[str], cwd: str) -> tuple[str, str] | None:
    """(full path of the link, full path it points to) for `ln -s TARGET LINK` with plain words, the target
    there and no link of that name yet; None for any other ln."""
    tokens = strip_wrappers(list(tokens))
    words = operands(tokens[1:])
    if len(words) != 2 or any(ch in w for w in words for ch in "$`*?[{"):
        return None
    if any(t.startswith("-") and t not in ("-s", "--symbolic", "-sv", "-vs") for t in tokens[1:]):
        return None
    link = os.path.normpath(os.path.join(cwd, os.path.expanduser(words[1])))
    if os.path.lexists(link) or os.path.isdir(link):
        return None
    target = os.path.normpath(os.path.join(os.path.dirname(link), os.path.expanduser(words[0])))
    return (link, target) if os.path.exists(target) else None


def through_link(tokens: list[str], link: tuple[str, str], cwd: str) -> list[str]:
    """The words of a command with each path through a link made earlier in the call (LINK/x) put as the path
    it points to; the link alone stays itself for rm and unlink, which remove only the link."""
    name, target = link
    removes = os.path.basename(tokens[0]) in ("rm", "unlink")
    out = []
    for word in tokens:
        full = os.path.normpath(os.path.join(cwd, os.path.expanduser(word))) if word and not word.startswith("-") \
            else None
        if full == name and (not removes or word.endswith(("/", "/."))):
            out.append(target)  # `rm -rf link/` goes through the link to what it points to
        elif full and full.startswith(name + os.sep):
            out.append(target + full[len(name):])
        else:
            out.append(word)
    return out


def makes_link(tokens: list[str]) -> bool:
    """`ln -s` (or `ln --symbolic`), after any wrappers."""
    tokens = strip_wrappers(list(tokens))
    if not tokens or os.path.basename(tokens[0]) != "ln":
        return False
    return any(t == "--symbolic" or (t.startswith("-") and not t.startswith("--") and "s" in t) for t in tokens[1:])


# The options that leave paths out of a formatter's run over a folder, and how their value is read: a regular
# expression searched in "/path" (black), a comma-separated list of paths or globs, or one path, name or glob.
FORMATTER_EXCLUDES = {
    "black": {"--extend-exclude": "regex", "--exclude": "regex", "--force-exclude": "regex"},
    "ruff": {"--extend-exclude": "list", "--exclude": "list"},
    "isort": {"--skip": "one", "-s": "one", "--skip-glob": "one", "--sg": "one", "--extend-skip": "one",
              "--extend-skip-glob": "one"},
    "autopep8": {"--exclude": "list"},
    "yapf": {"--exclude": "one", "-e": "one"},
    "eslint": {"--ignore-pattern": "one"},
}


def formatter_excludes(tokens: list[str]) -> Callable[[str], bool] | None:
    """A test for the paths (relative to where the tool runs) that a formatter's own options leave out of its run
    over a folder: black's --extend-exclude, ruff's --extend-exclude, isort's --skip-glob, autopep8's and yapf's
    --exclude, eslint's --ignore-pattern, prettier's !patterns. None when it leaves nothing out."""
    program = os.path.basename(tokens[0]) if tokens else ""
    options = FORMATTER_EXCLUDES.get(program, {})
    regexes, patterns = [], []
    at = 1
    while at < len(tokens):
        word = tokens[at]
        name, equals, value = word.partition("=") if word.startswith("--") else (word, "", "")
        if name in options:
            if not equals:
                value = tokens[at + 1] if at + 1 < len(tokens) else ""
                at += 1
            if options[name] == "regex":
                regexes.append(value)
            elif options[name] == "list":
                patterns += [p.strip() for p in value.split(",") if p.strip()]
            else:
                patterns.append(value)
        elif program == "prettier" and word.startswith("!") and len(word) > 1:
            patterns.append(word[1:])
        at += 1
    if not regexes and not patterns:
        return None
    compiled = []
    for regex in regexes:
        try:
            compiled.append(re.compile(regex))
        except re.error:
            pass

    def left_out(path):
        path = os.path.normpath(path)
        path = "" if path == "." else path
        if any(r.search("/" + path) for r in compiled):
            return True
        for pattern in patterns:
            pattern = pattern.strip("/").removeprefix("./")
            if not pattern:
                continue
            if path == pattern or path.startswith(pattern + "/") or fnmatch.fnmatch(path, pattern) \
                    or ("/" not in pattern and any(fnmatch.fnmatch(part, pattern) for part in path.split("/"))):
                return True  # the path, a folder above it, a glob it fits, or (isort --skip) a name in it
        return False
    return left_out
