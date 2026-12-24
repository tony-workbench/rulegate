"""Programs that run other programs (sudo, env, xargs, npx, python -m, ssh), and how their options are told from their words."""

from __future__ import annotations

import os
import re
import shlex
from dataclasses import dataclass

from .. import scripts, search


@dataclass(frozen=True)
class Wrapper:
    """How a program that runs another command reads its own options and words before that command.

    `values` take the next word (sudo -u root). `positional` is how many words come before the command
    (timeout's 5, flock's lock file). `cwd` options name the folder the command runs in (env -C data);
    `split` options give the command as one string split into words (env -S 'rm -rf x'); `shell`
    options give a command line a shell runs (flock -c '...'). With `joined`, the words after it are
    joined into one command line for a shell (watch rm -rf x), unless one of the `plain` options is given.
    """
    values: frozenset = frozenset()
    positional: int = 0
    cwd: frozenset = frozenset()
    split: frozenset = frozenset()
    shell: frozenset = frozenset()
    joined: bool = False
    plain: frozenset = frozenset()


def _wrapper(values=(), positional=0, cwd=(), split=(), shell=(), joined=False, plain=()):
    return Wrapper(frozenset(values), positional, frozenset(cwd), frozenset(split), frozenset(shell), joined,
                   frozenset(plain))


# Programs that run the command after them. busybox and toybox run the program named after them
# (busybox rm -rf x is rm -rf x).
WRAPPERS = {
    "sudo": _wrapper({"-u", "-g", "-C", "-h", "-p", "-r", "-t", "-U", "-T", "--user", "--group", "--host", "--prompt",
                      "--role", "--type", "--other-user", "--close-from", "--command-timeout"}, cwd={"-D", "--chdir"}),
    "doas": _wrapper({"-u", "-C"}),
    "time": _wrapper({"-f", "--format", "-o", "--output"}),
    "nohup": _wrapper(), "command": _wrapper(), "builtin": _wrapper(), "exec": _wrapper({"-a"}),
    "nice": _wrapper({"-n", "--adjustment"}),
    "ionice": _wrapper({"-c", "-n", "-p", "-P", "-u", "--class", "--classdata"}),
    "timeout": _wrapper({"-s", "--signal", "-k", "--kill-after"}, positional=1),
    "env": _wrapper({"-u", "--unset", "-P"}, cwd={"-C", "--chdir"}, split={"-S", "--split-string"}),
    "stdbuf": _wrapper({"-i", "-o", "-e", "--input", "--output", "--error"}),
    "unbuffer": _wrapper(), "setsid": _wrapper(), "chronic": _wrapper(), "caffeinate": _wrapper({"-t", "-w"}),
    "chrt": _wrapper({"-T", "-P", "-D"}, positional=1), "taskset": _wrapper(positional=1),
    "flock": _wrapper({"-w", "--wait", "--timeout", "-E", "--conflict-exit-code"}, positional=1, shell={"-c", "--command"}),
    "watch": _wrapper({"-n", "--interval", "-q", "--equexit"}, joined=True, plain={"-x", "--exec"}),
    "script": _wrapper({"-E", "--echo", "-I", "--log-in", "-O", "--log-out", "-B", "--log-io", "-T", "--log-timing",
                        "-m", "--logging-format", "-F"}, positional=1, shell={"-c", "--command"}),
    "su": _wrapper({"-s", "--shell", "-g", "--group", "-G", "--supp-group"}, shell={"-c", "--command"}),
    "runuser": _wrapper({"-s", "--shell", "-g", "--group", "-G", "--supp-group", "-u", "--user"}, shell={"-c", "--command"}),
    "npx": _wrapper({"-p", "--package"}, shell={"-c", "--call"}), "bunx": _wrapper({"-p", "--package"}),
    # uvx TOOL runs the Python tool TOOL (fetched into a throwaway environment), as `TOOL` itself does.
    "uvx": _wrapper({"--from", "--with", "-w", "--with-editable", "--with-requirements", "--python", "-p", "--index",
                     "--index-url", "--extra-index-url", "--default-index", "-i", "--find-links", "-f", "--constraints",
                     "-c", "--overrides", "--build-constraints", "-b", "--env-file", "--directory", "--project",
                     "--cache-dir", "--color", "--config-file", "--python-preference", "--refresh-package",
                     "--reinstall-package", "--upgrade-package", "-P", "--exclude-newer", "--index-strategy",
                     "--keyring-provider", "--resolution", "--prerelease", "--link-mode", "--compile-bytecode"}),
    "busybox": _wrapper(), "toybox": _wrapper(),
    # macOS: arch -arm64 CMD runs CMD for another architecture; xcrun CMD runs a developer tool.
    "arch": _wrapper({"-arch", "-e", "-d"}),
    "xcrun": _wrapper({"--sdk", "-sdk", "--toolchain", "-toolchain"}),
}
# Wrappers named by two words (uv run x.py, poetry run pytest).
WRAPPER_PAIRS = {
    ("uv", "run"): _wrapper({"--with", "-w", "--python", "-p", "--package", "--extra", "--group", "--env-file",
                             "--project", "--with-requirements"}, cwd={"--directory"}),
    ("poetry", "run"): _wrapper(), ("pipenv", "run"): _wrapper(), ("pnpm", "exec"): _wrapper(),
    ("npm", "exec"): _wrapper({"--package", "-p"}, shell={"-c", "--call"}),
    ("npm", "x"): _wrapper({"--package", "-p"}, shell={"-c", "--call"}),
    ("pnpm", "dlx"): _wrapper({"--package", "-p"}, shell={"-c", "--shell-mode"}),
    ("yarn", "dlx"): _wrapper({"--package", "-p"}), ("bun", "x"): _wrapper({"--package", "-p"}),
    ("conda", "run"): _wrapper({"-n", "--name", "-p", "--prefix"}, cwd={"--cwd"}),
    ("dotenv", "run"): _wrapper(),
    # hatch run, pdm run and rye run run the command in the project's environment (`hatch run black src` is `black src`).
    ("hatch", "run"): _wrapper(), ("pdm", "run"): _wrapper({"-p", "--project"}), ("rye", "run"): _wrapper(),
    ("pipx", "run"): _wrapper({"--spec", "--python", "--pip-args", "--index-url", "-i", "--backend", "--path"}),
}
# Programs that fetch the package they run when it is not already installed: `npx X`, `uvx X`, `pipx run X`.
# For the JavaScript ones, a package the project already has in node_modules/.bin is run from there (npx), or is
# the same package the project already depends on (pnpm dlx, yarn dlx): no new code comes from the internet.
FETCHING_RUNNERS = {("uvx",), ("pipx", "run"), ("npx",), ("bunx",), ("pnpm", "dlx"), ("yarn", "dlx"), ("npm", "exec"),
                    ("npm", "x"), ("bun", "x")}
NODE_FETCHERS = {("npx",), ("bunx",), ("npm", "exec"), ("npm", "x"), ("bun", "x"), ("pnpm", "dlx"), ("yarn", "dlx")}
# Modules that are a program's own command: `python -m black x` runs black as `black x` does.
MODULE_PROGRAMS = {
    "black": ["black"], "ruff": ["ruff"], "isort": ["isort"], "autopep8": ["autopep8"], "yapf": ["yapf"],
    "autoflake": ["autoflake"], "pyupgrade": ["pyupgrade"], "docformatter": ["docformatter"],
    "pytest": ["pytest"], "mypy": ["mypy"], "flake8": ["flake8"], "pylint": ["pylint"], "pyright": ["pyright"],
    "pycodestyle": ["pycodestyle"], "pydocstyle": ["pydocstyle"], "pyflakes": ["pyflakes"], "bandit": ["bandit"],
    "vulture": ["vulture"], "codespell": ["codespell"], "coverage": ["coverage"],
    "pip": ["pip"], "pipx": ["pipx"], "uv": ["uv"], "twine": ["twine"], "poetry": ["poetry"], "pdm": ["pdm"],
    "hatch": ["hatch"], "tox": ["tox"], "nox": ["nox"], "pre_commit": ["pre-commit"],
    "jupyter": ["jupyter"], "nbconvert": ["jupyter", "nbconvert"], "papermill": ["papermill"],
    "alembic": ["alembic"], "dvc": ["dvc"], "mkdocs": ["mkdocs"], "sphinx": ["sphinx-build"],
    "openapi_python_client": ["openapi-python-client"], "datamodel_code_generator": ["datamodel-codegen"],
    "sqlite3": ["sqlite3"], "great_expectations": ["great_expectations"],
}
# Interpreter options that take the next word as their value (python -W ignore -m black).
PYTHON_VALUE_LETTERS = set("WX")


def module_program(tokens: list[str], cwd: str = ".") -> list[str] | None:
    """`python -m black x` as `black x`: (program tokens) for a module MODULE_PROGRAMS lists, else None.

    A module file of the same name in the working folder (black.py, black/__main__.py) is what python runs
    instead, so then the command is left as it is (Classifier.python_module reads that file)."""
    if not tokens or scripts.program_name(tokens[0]) not in ("python", "pypy"):
        return None
    at = 1
    while at < len(tokens):
        word = tokens[at]
        if word == "-m":
            break
        if not word.startswith("-") or word.startswith("--") or word == "-":
            return None
        letters = word[1:]
        if "c" in letters:
            return None
        if letters.endswith("m"):
            # -um black: the module joined to other letters
            break
        if letters[-1] in PYTHON_VALUE_LETTERS:
            at += 1
        at += 1
    if at + 1 >= len(tokens):
        return None
    module, rest = tokens[at + 1], tokens[at + 2:]
    program = MODULE_PROGRAMS.get(module)
    if program is None:
        return None
    base = os.path.join(cwd, module)
    if os.path.isfile(base + ".py") or os.path.isfile(os.path.join(base, "__main__.py")):
        return None
    return list(program) + list(rest)


def installed_node_program(name: str, cwd: str) -> bool:
    """True when node_modules/.bin/NAME is in the working folder or a folder above it."""
    folder = os.path.abspath(cwd)
    while True:
        if os.path.exists(os.path.join(folder, "node_modules", ".bin", name)):
            return True
        parent = os.path.dirname(folder)
        if parent == folder:
            return False
        folder = parent


# Programs that are another one under a second name: GNU tools on macOS (grm, gtimeout) and secure delete.
SAME_AS = {"srm": "rm", "grm": "rm", "gmv": "mv", "gcp": "cp", "gln": "ln", "gdd": "dd", "gsed": "sed",
           "gtruncate": "truncate", "gshred": "shred", "gtee": "tee", "gfind": "find", "gxargs": "xargs",
           "gtimeout": "timeout", "genv": "env", "gstdbuf": "stdbuf", "gunlink": "unlink", "grmdir": "rmdir"}
SHELLS = scripts.SHELL_NAMES

ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
VARIABLE = re.compile(r"\$(?:([A-Za-z_][A-Za-z0-9_]*|[0-9])|\{([A-Za-z_][A-Za-z0-9_]*|[0-9])\})")
# Put before a $ or ` the shell expands: LIVE outside quotes (the result is split into words), LIVE_QUOTED
# inside double quotes (it is not). A $ in single quotes, or after a backslash, gets neither.
LIVE, LIVE_QUOTED = "\ue000", "\ue001"

# A process substitution's place on the line: <(cmd) or >(cmd).
PROCSUB = re.compile(r"RULEGATEPROCSUB(\d+)")

OUTPUT_REDIRECTS = {">", ">>", ">|", "&>", "&>>"}

FIND_RUNS = {"-exec", "-execdir", "-ok", "-okdir"}
# Options that come before a subcommand and take a value; "cwd" means the value is a folder to work in.
_PIP_OPTIONS = {
    "-q": "flag", "--quiet": "flag", "-v": "flag", "--verbose": "flag", "--no-cache-dir": "flag", "--no-input": "flag",
    "--disable-pip-version-check": "flag", "--isolated": "flag", "--no-color": "flag", "--require-virtualenv": "flag",
    "--python": "value", "--log": "value", "--proxy": "value", "--retries": "value", "--timeout": "value",
    "--trusted-host": "value", "--cert": "value", "--client-cert": "value", "--cache-dir": "value",
}
GLOBAL_OPTIONS = {
    # "*": what any other option before the subcommand is (git --no-pager, -P, --literal-pathspecs ...).
    "git": {"-C": "cwd", "-c": "value", "--git-dir": "value", "--work-tree": "cwd", "--namespace": "value",
            "--config-env": "value", "--super-prefix": "value", "--attr-source": "value", "*": "flag"},
    "pip": _PIP_OPTIONS, "pip3": _PIP_OPTIONS,
    "alembic": {"-c": "value", "--config": "value", "-n": "value", "--name": "value", "-x": "value",
                "--raiseerr": "flag"},
    "make": {"-C": "cwd", "--directory": "cwd", "-f": "value"},
    "npm": {"--prefix": "cwd", "--silent": "flag", "-s": "flag", "-q": "flag", "--quiet": "flag", "--no-audit": "flag",
            "--no-fund": "flag", "--no-progress": "flag", "--registry": "value", "--loglevel": "value"},
    "terraform": {"-chdir": "cwd"},
    "tofu": {"-chdir": "cwd"},
    "kubectl": {"-n": "value", "--namespace": "value", "--context": "value", "--kubeconfig": "value",
                "--cluster": "value", "--user": "value", "-s": "value", "--server": "value", "--as": "value",
                "--request-timeout": "value", "-v": "value", "-A": "flag", "--all-namespaces": "flag",
                "--insecure-skip-tls-verify": "flag"},
}
# kubectl options that take the next word as their value, wherever they stand.
KUBECTL_VALUES = {"-n", "--namespace", "--context", "--kubeconfig", "--cluster", "--user", "-s", "--server", "--as",
                  "-l", "--selector", "-o", "--output", "--field-selector", "--grace-period", "--timeout", "-p",
                  "--patch", "--type", "-f", "--filename", "-c", "--container", "--request-timeout", "-v"}
XARGS_VALUE_OPTIONS = {"-n", "-P", "-L", "-s", "-d", "-E", "-a", "-I", "--max-args", "--max-procs", "--delimiter",
                       "--arg-file", "--max-chars", "--max-lines", "--process-slot-var"}
# xargs options that take their value in the same word only (-i, -iR, --replace=R, -e, -l).
XARGS_ATTACHED = {"-I", "-n", "-P", "-L", "-s", "-d", "-E", "-a", "-i", "-e", "-l"}

# Files a command may write to that are not files on disk.
DEVICES = {"/dev/null", "/dev/stdout", "/dev/stderr", "/dev/tty", "/dev/zero"}

# Files one tool call may act on before it is asked about.
ACTION_LIMIT = 200

# Task runners whose files are read (Makefile, package.json, justfile).
MAKES = {"make", "gmake"}
# Programs that pack or unpack the files they are given: (the ending they add, whether they keep the file they read,
# whether they unpack).
COMPRESSORS = {"gzip": (".gz", False, False), "pigz": (".gz", False, False), "gunzip": (".gz", False, True),
               "bzip2": (".bz2", False, False), "bunzip2": (".bz2", False, True), "xz": (".xz", False, False),
               "unxz": (".xz", False, True), "lzma": (".lzma", False, False), "zstd": (".zst", True, False),
               "unzstd": (".zst", True, True), "lz4": (".lz4", True, False)}

PACKAGE_RUNNERS = {"npm", "yarn", "pnpm", "bun"}

# Programs that run a container, and how their options are read.
CONTAINER_PROGRAMS = {"docker", "podman", "nerdctl", "finch"}
COMPOSE_PROGRAMS = {"docker-compose", "podman-compose"}

# Programs that run code given on the command line (python -c "..."), by name without its version.
INTERPRETERS = set(scripts.INTERPRETERS)
# Code or a command that is only a variable or a command's output: what it does is known only when it runs.
RUN_TIME_ONLY = re.compile(r"\s*(?:\$[A-Za-z_][A-Za-z0-9_]*|\$\{[^}]*\}|\$\(.*\)|`.*`)\s*", re.S)
# A word xargs or find -exec passes on that cannot be known before the command runs.
UNKNOWN_INPUT = "${RULEGATE_UNKNOWN_INPUT}"


# Leading verbs this general are no sign of what a program does ("run the test suite", "open a shell").
GENERAL_VERBS = {"run", "open", "read", "view", "print", "take", "make", "use", "show", "check", "add"}


def lead_verbs(description: str) -> set[str]:
    """The stems of the verbs a kind's description starts with.

    The verbs come first, joined by commas, "or" or "and"; the first one not
    followed by such a joint is the last: "delete, remove or erase a file" gives
    delet, remov, eras, and "push commits to a git remote" gives push.
    """
    tokens = re.findall(r"[a-z]+|,", description.lower())
    verbs = set()
    for at, word in enumerate(tokens):
        if word in (",", "or", "and"):
            continue
        if word not in GENERAL_VERBS:
            verbs.add(search.stem(word))
        following = tokens[at + 1] if at + 1 < len(tokens) else ""
        if following not in (",", "or", "and"):
            break
    return verbs


def xargs_parts(tokens: list[str]) -> tuple[list[tuple[str, str | None]], list[str]]:
    """(options as (name, value) pairs, the command after them) for an xargs command line.

    One reader of xargs's options for every use, so an option's value (-n 1, -P 4) is never taken for
    the command, and -I is found wherever it sits among the options.
    """
    rest, options = list(tokens[1:]), []
    while rest and rest[0].startswith("-") and rest[0] != "-":
        option = rest.pop(0)
        if option == "--":
            break
        name, equals, inline = option.partition("=")
        if option.startswith("--") and equals:
            options.append((name, inline))
        elif option in XARGS_VALUE_OPTIONS:
            options.append((option, rest.pop(0) if rest else None))
        elif not option.startswith("--") and option[:2] in XARGS_ATTACHED and len(option) > 2:
            options.append((option[:2], option[2:]))
        else:
            options.append((option, None))
    return options, rest


def xargs_options(tokens: list[str]) -> list[str]:
    """The names of the options xargs is given before its command."""
    return [name for name, _ in xargs_parts(tokens)[0]]


def runs_its_input(tokens: list[str]) -> bool:
    """A shell or interpreter with no script file, so it runs what is piped into it (curl ... | sh)."""
    if os.path.basename(tokens[0]) in SHELLS:
        return scripts.shell_start(tokens)[0] == "stdin"
    start = scripts.interpreter_start(tokens)
    return start is not None and start[0] == "stdin"


def unwrap(tokens: list[str], cwd: str = ".", fetched: list | None = None) -> tuple[list[str], str]:
    """The command a wrapper runs, and the folder it runs in: (tokens, cwd).

    `timeout -s KILL 5 rm x` runs `rm x`; `env -C data rm x` runs it in data; `env -S 'rm x'` splits the
    string into the command; `watch rm x`, `flock f -c 'rm x'` and `script -c 'rm x'` give a command
    line to a shell, read here as `sh -c 'rm x'`. Leading NAME=value words are dropped. A module run as a
    program (`python -m black x`, `uv run python -m black x`) is that program (`black x`).

    A runner that fetches the package it runs when it is not installed (`uvx ruff`, `pipx run black`,
    `npx cowsay` with no node_modules/.bin/cowsay) adds its words to `fetched`, a list, when given.
    """
    tokens = list(tokens)
    while tokens:
        head = os.path.basename(tokens[0])
        if head in SAME_AS:
            tokens[0] = SAME_AS[head]
            head = tokens[0]
        if tokens[:3] == ["uv", "tool", "run"]:
            tokens = ["uvx"] + tokens[3:]  # `uv tool run X` is `uvx X`
            head = "uvx"
        program = module_program(tokens, cwd)
        if program is not None:
            tokens = program
            continue
        spec, used = WRAPPERS.get(head), 1
        if spec is None and len(tokens) > 1:
            spec = WRAPPER_PAIRS.get((head, tokens[1]))
            used = 2
        if spec is None:
            if ASSIGNMENT.match(tokens[0]):
                tokens.pop(0)
                continue
            break
        rest, line, joined, positional = tokens[used:], None, spec.joined, spec.positional
        while rest:
            option = rest[0]
            if option == "--":
                rest.pop(0)
                break
            if not option.startswith("-") or option == "-":
                if positional:
                    rest.pop(0)
                    positional -= 1
                    continue
                break
            rest.pop(0)
            name, equals, inline = option.partition("=") if option.startswith("--") else (option, "", "")
            if not option.startswith("--") and len(option) > 2 and option[:2] in spec.cwd | spec.split | spec.shell:
                name, equals, inline = option[:2], "=", option[2:]
            elif not option.startswith("--") and option not in spec.values:
                # `script -qc CMD`, `sudo -nu bob CMD`: the first letter that takes a value has the rest of the
                # word as its value, or the next word when it is the last letter.
                at = next((i for i, ch in enumerate(option) if i and "-" + ch in
                           spec.values | spec.cwd | spec.split | spec.shell), None)
                if at is not None:
                    name, equals, inline = "-" + option[at], "=" if option[at + 1:] else "", option[at + 1:]
            taken = (lambda: inline) if equals else (lambda: rest.pop(0) if rest else "")
            if name in spec.cwd:
                cwd = os.path.normpath(os.path.join(cwd, os.path.expanduser(taken())))
            elif name in spec.split:
                value = taken()
                try:
                    rest = shlex.split(value) + rest
                except ValueError:
                    line = value
            elif name in spec.shell:
                line = taken()
            elif name in spec.plain:
                joined = False
            elif name in spec.values and not equals and rest:
                rest.pop(0)
        if line is not None:
            return ["sh", "-c", line], cwd
        if joined and rest:
            return ["sh", "-c", " ".join(rest)], cwd
        if (head, tokens[1] if len(tokens) > 1 else "") == ("uv", "run") and rest and rest[0].endswith(".py"):
            rest = ["python"] + rest  # uv run x.py runs x.py with python
        runner = tuple(tokens[:used])
        if fetched is not None and runner in FETCHING_RUNNERS and rest and not rest[0].startswith(("-", ".", "/")) \
                and not (runner in NODE_FETCHERS and installed_node_program(rest[0], cwd)):
            fetched.append(" ".join(tokens[:used] + rest[:1]))
        tokens = rest
    return tokens, cwd


def strip_wrappers(tokens: list[str]) -> list[str]:
    return unwrap(tokens)[0]


def take_global_options(tokens: list[str], cwd: str) -> tuple[list[str], str]:
    """Drop options that come before a subcommand (git -C dir push). Returns (tokens, cwd)."""
    options = GLOBAL_OPTIONS.get(os.path.basename(tokens[0]))
    if not options:
        return tokens, cwd
    rest = list(tokens[1:])
    while rest and rest[0].startswith("-"):
        option, equals, inline = rest[0].partition("=")
        how = options.get(option, options.get("*"))
        if how is None:
            break
        rest.pop(0)
        if how == "flag":
            continue
        value = inline if equals else (rest.pop(0) if rest else "")
        if how == "cwd":
            cwd = os.path.normpath(os.path.join(cwd, os.path.expanduser(value)))
    return [tokens[0], *rest], cwd


def kubectl_words(tokens: list[str]) -> list[str]:
    """kubectl's words in the order the vocabulary lists them: the verb, the resource type, then the rest.
    Options before the type move after it (`kubectl delete -n x jobs --all`), and TYPE/NAME is split
    (`kubectl delete ns/research` is `kubectl delete ns research`)."""
    if len(tokens) < 2 or os.path.basename(tokens[0]) != "kubectl" or tokens[1].startswith("-"):
        return tokens
    verb, rest, moved, at = tokens[1], tokens[2:], [], 0
    while at < len(rest) and rest[at].startswith("-"):
        moved.append(rest[at])
        if rest[at] in KUBECTL_VALUES and at + 1 < len(rest):
            moved.append(rest[at + 1])
            at += 1
        at += 1
    rest = rest[at:]
    if rest and re.fullmatch(r"[a-z][a-z0-9.-]*/[\w.-]+", rest[0]):
        kind, _, name = rest[0].partition("/")
        rest = [kind, name] + rest[1:]
    return [tokens[0], verb] + rest + moved


def xargs_command(tokens: list[str], keep: bool = False) -> list[str]:
    """The command xargs runs; without `keep`, a bare {} it puts the input in is dropped."""
    rest = xargs_parts(tokens)[1]
    return rest if keep else [t for t in rest if t != "{}"]


def xargs_replace(tokens: list[str]) -> str | None:
    """The word xargs replaces with each input line (-I R, -IR, -i, --replace=R), or None."""
    for name, value in xargs_parts(tokens)[0]:
        if name == "-I":
            return value
        if name in ("-i", "--replace"):
            return value or "{}"
    return None


def target_folder_last(tokens: list[str]) -> list[str]:
    """`mv -t DIR a b` (also -vt DIR, -tDIR, --target-directory DIR and =DIR) as `mv a b DIR/`, the order the
    vocabulary's patterns for mv and cp read: the sources, then where they go. Other commands stay as they are."""
    if not tokens or os.path.basename(tokens[0]) not in ("mv", "cp", "install", "ln"):
        return tokens
    out, folder, rest = [tokens[0]], None, list(tokens[1:])
    while rest:
        word = rest.pop(0)
        name, equals, value = word.partition("=")
        if word == "--":
            out += [word] + rest
            break
        if name.startswith("--t") and "--target-directory".startswith(name):
            folder = value if equals else (rest.pop(0) if rest else None)
        elif word.startswith("-") and not word.startswith("--") and "t" in word.split("S")[0]:
            letters, _, value = word.partition("t")  # -S SUFFIX takes the rest of its word: a t in it is no option
            folder = value or (rest.pop(0) if rest else None)
            out += [letters] if len(letters) > 1 else []
        else:
            out.append(word)
    return out + [os.path.join(folder, "")] if folder else tokens


def forced(tokens: list[str]) -> bool:
    """True for rm, unlink or rmdir told to ignore paths that are not there (-f, --force)."""
    if os.path.basename(tokens[0]) not in ("rm", "srm", "grm"):
        return False
    for token in tokens[1:]:
        if token == "--":
            break
        if token == "--force" or (token.startswith("-") and not token.startswith("--") and "f" in token[1:]):
            return True
    return False


def git_sub(tokens: list[str]) -> str | None:
    """The subcommand of a git command, or None."""
    if os.path.basename(tokens[0]) != "git":
        return None
    words = [t for t in tokens[1:] if not t.startswith("-")]
    return words[0] if words else None


def argv_matches(tokens: list[str], argv: list[str] | None) -> bool:
    if len(tokens) < len(argv) or tokens[1: len(argv)] != argv[1:]:
        return False
    head = tokens[0]
    if head == argv[0]:
        return True
    if "/" not in argv[0]:
        return os.path.basename(head) == argv[0]  # /usr/bin/rm is rm
    return os.path.normpath(head) == os.path.normpath(argv[0])  # ./scripts/x.sh is scripts/x.sh


def has_flag(tokens: list[str], flag: str) -> bool:
    for token in tokens:
        if token == "--":
            return False
        if token == flag or (flag.startswith("--") and token.startswith(flag + "=")):
            return True
        if len(flag) == 2 and flag[0] == "-" and token.startswith("-") and not token.startswith("--") and flag[1] in token[1:]:
            return True
    return False


# Options of common file commands that take the next word as their value, which is no file to act on.
OPTION_VALUES = {
    "truncate": {"-s", "--size", "-r", "--reference"},
    "touch": {"-d", "--date", "-t", "-r", "--reference"},
    "head": {"-n", "-c", "--lines", "--bytes"},
    "tail": {"-n", "-c", "--lines", "--bytes"},
    "mkdir": {"-m", "--mode"},
    "shred": {"-n", "-s", "--iterations", "--size", "--random-source"},
    "split": {"-l", "-b", "-n", "-a", "-C", "--lines", "--bytes", "--number", "--suffix-length"},
    # Formatters and fixers: the options whose value is a pattern, a setting or a file to report to, not a path
    # they format (`black . --extend-exclude src/api/generated` formats ., leaving that folder out).
    "black": {"--extend-exclude", "--exclude", "--force-exclude", "--include", "-l", "--line-length", "-t",
              "--target-version", "--config", "-W", "--workers", "--stdin-filename", "--python-cell-magics",
              "--required-version"},
    "ruff": {"--extend-exclude", "--exclude", "--config", "--line-length", "--target-version", "--select", "--ignore",
             "--extend-select", "--per-file-ignores", "--extend-per-file-ignores", "--stdin-filename", "--output-format",
             "-o", "--output-file", "--fixable", "--unfixable", "--range", "--cache-dir"},
    "isort": {"--skip", "-s", "--skip-glob", "--sg", "--extend-skip", "--extend-skip-glob", "--settings-path", "--sp",
              "--settings-file", "--profile", "-l", "--line-length", "--src", "-p", "--project"},
    "autopep8": {"--exclude", "--select", "--ignore", "--max-line-length", "--global-config", "--line-range",
                 "--range", "--indent-size", "-j", "--jobs", "-p", "--pep8-passes"},
    "yapf": {"--exclude", "-e", "--style", "-l", "--lines"},
    "prettier": {"--ignore-path", "--config", "--plugin", "--parser", "--print-width", "--tab-width", "--trailing-comma",
                 "--end-of-line", "--log-level", "--cache-location", "--stdin-filepath", "--cache-strategy",
                 "--arrow-parens", "--quote-props", "--prose-wrap", "--html-whitespace-sensitivity",
                 "--embedded-language-formatting", "--config-precedence"},
    "eslint": {"--ignore-pattern", "-c", "--config", "--ext", "--rulesdir", "--resolve-plugins-relative-to", "--parser",
               "--parser-options", "--plugin", "--rule", "--global", "--env", "-f", "--format", "-o", "--output-file",
               "--max-warnings", "--cache-location", "--ignore-path", "--fix-type", "--stdin-filename"},
}


def operands(tokens: list[str], program: str | None = None) -> list[str]:
    """Arguments that are not options. Everything after "--" is an operand.

    With `program`, the word after one of its options that takes a value (truncate -s 0) is that
    option's value, not an operand.
    """
    takes = OPTION_VALUES.get(os.path.basename(program or ""), set())
    out, after, skip = [], False, False
    for token in tokens:
        if skip:
            skip = False
        elif after or not token.startswith("-"):
            out.append(token)
        elif token == "--":
            after = True
        elif token in takes:
            skip = True
    return out
