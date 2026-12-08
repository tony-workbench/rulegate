"""Turn a tool call into the actions it would perform.

Which commands and tools perform which kind of action, and which paths are
which kind of file, is data in the graph (ActionKind.commands, ActionKind.tools,
ResourceKind.globs). This file only knows shell syntax and the argument syntax
of a few general tools (cd, sudo, env, bash -c, xargs, find, git -C, and the
programs that empty or replace a file), so that it can tell what a command touches.
"""

import fnmatch
import functools
import glob as globlib
import hashlib
import itertools
import json
import os
import re
import shlex
import subprocess
from dataclasses import dataclass, field

from . import gate, queries, scripts, search

SEPARATORS = {"&&", "||", ";", ";;", "|", "|&", "&", "(", ")"}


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


def module_program(tokens, cwd="."):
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


def installed_node_program(name, cwd):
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
# Words of the shell's own that start or end a block; the command after them is what runs.
# Words that start and end a command made of other commands: a group, a loop, an if or a case.
GROUP_OPENERS = {"{", "for", "while", "until", "if", "case", "select"}
GROUP_CLOSERS = {"}", "done", "fi", "esac"}
SHELL_KEYWORDS = {"do", "done", "then", "else", "elif", "if", "fi", "while", "until", "!", "{", "}", "esac"}
ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
VARIABLE = re.compile(r"\$(?:([A-Za-z_][A-Za-z0-9_]*|[0-9])|\{([A-Za-z_][A-Za-z0-9_]*|[0-9])\})")
# Put before a $ or ` the shell expands: LIVE outside quotes (the result is split into words), LIVE_QUOTED
# inside double quotes (it is not). A $ in single quotes, or after a backslash, gets neither.
LIVE, LIVE_QUOTED = "\ue000", "\ue001"
EXPANSION = re.compile("([" + LIVE + LIVE_QUOTED + r"])(?:\$(?:\{([A-Za-z_][A-Za-z0-9_]*|[0-9])\}|([A-Za-z_][A-Za-z0-9_]*|[0-9]))"
                       r"|)")
# What a variable may hold and still be split into plain words: no quotes, operators or expansions.
SHELL_SYNTAX = re.compile(r"""[;&|<>()$`'"\\\n]""")
# A process substitution's place on the line: <(cmd) or >(cmd).
PROCSUB = re.compile(r"RULEGATEPROCSUB(\d+)")
# What `$(mktemp -d)` stands for: a new, empty folder in the temporary folder, outside the repository.
MADE_BY_MKTEMP = "tmp.made-by-mktemp"
OUTPUT_REDIRECTS = {">", ">>", ">|", "&>", "&>>"}
REPLACING_REDIRECTS = {">", ">|", "&>"}  # these empty the file first; >> adds to it
FIND_FILTERS = {"-name", "-iname", "-path", "-ipath", "-wholename", "-type"}
FIND_VALUE_OPTIONS = {"-type", "-maxdepth", "-mindepth", "-newer", "-mtime", "-mmin", "-size", "-user", "-group", "-perm", "-regex", "-iregex"}
FIND_RUNS = {"-exec", "-execdir", "-ok", "-okdir"}
# Options that come before a subcommand and take a value; "cwd" means the value is a folder to work in.
GLOBAL_OPTIONS = {
    "git": {"-C": "cwd", "-c": "value", "--git-dir": "value", "--work-tree": "cwd"},
    "make": {"-C": "cwd", "--directory": "cwd", "-f": "value"},
    "npm": {"--prefix": "cwd"},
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
PARALLEL_VALUE_OPTIONS = {"-j", "--jobs", "-S", "--sshlogin", "--sshloginfile", "--slf", "-I", "-n", "--max-args", "-N",
                          "-L", "--max-lines", "-d", "--delimiter", "-a", "--arg-file", "-C", "--colsep", "--joblog",
                          "--results", "--res", "--tmpdir", "--timeout", "--delay", "--retries", "--env", "--workdir",
                          "--wd", "-E", "--tag-string", "--termseq", "--memfree", "--load", "--nice", "--basefile",
                          "--bf", "--return", "--transfer-file", "--tf", "--sshdelay", "--block", "--rpl", "--halt"}
# Paths that are standard input: a script read from one is what the command is given there.
STDIN_PATHS = {"/dev/stdin", "/dev/fd/0", "/proc/self/fd/0"}
# Files a command may write to that are not files on disk.
DEVICES = {"/dev/null", "/dev/stdout", "/dev/stderr", "/dev/tty", "/dev/zero"}
WALK_LIMIT = 5000
LISTED_FILES = 200  # files a listing (find, ls, git ls-files) given to a delete is read for at most
# How much one tool call may cost to check: entries looked at on disk (by find, and by a delete of a folder)
# and files acted on. Past either, the call is asked about instead of read further.
WORK_LIMIT = 20000
ACTION_LIMIT = 200

# Task runners whose files are read (Makefile, package.json, justfile).
MAKES = {"make", "gmake"}
# Programs that pack or unpack the files they are given: (the ending they add, whether they keep the file they read,
# whether they unpack).
COMPRESSORS = {"gzip": (".gz", False, False), "pigz": (".gz", False, False), "gunzip": (".gz", False, True),
               "bzip2": (".bz2", False, False), "bunzip2": (".bz2", False, True), "xz": (".xz", False, False),
               "unxz": (".xz", False, True), "lzma": (".lzma", False, False), "zstd": (".zst", True, False),
               "unzstd": (".zst", True, True), "lz4": (".lz4", True, False)}
# JavaScript tools `yarn NAME` and `pnpm NAME` run from node_modules/.bin when no script has that name.
NODE_TOOLS = {"prettier", "eslint", "biome", "tsc", "jest", "vitest", "mocha", "rimraf", "del-cli", "prisma", "knex",
              "sequelize", "typeorm", "drizzle-kit", "webpack", "vite", "rollup", "esbuild", "next", "nuxt", "stylelint"}
PACKAGE_RUNNERS = {"npm", "yarn", "pnpm", "bun"}
NPM_SCRIPT_WORDS = {"test": "test", "t": "test", "tst": "test", "start": "start", "stop": "stop", "restart": "restart"}
# Words yarn and pnpm read as their own commands, not as the name of a script.
RUNNER_OWN_WORDS = {
    "yarn": {"add", "install", "remove", "upgrade", "up", "init", "info", "why", "list", "global", "cache", "config",
             "publish", "pack", "login", "logout", "link", "unlink", "outdated", "audit", "version", "versions",
             "workspace", "workspaces", "dlx", "exec", "node", "bin", "set", "plugin", "constraints", "dedupe", "npm",
             "patch", "patch-commit", "explain", "rebuild", "import", "licenses", "owner", "tag", "team", "help",
             "autoclean", "check", "create", "generate-lock-entry", "policies", "unplug", "search", "stage"},
    "pnpm": {"add", "install", "i", "remove", "rm", "uninstall", "un", "update", "up", "upgrade", "init", "import",
             "link", "ln", "unlink", "list", "ls", "outdated", "why", "audit", "publish", "pack", "exec", "dlx", "create",
             "store", "server", "root", "bin", "config", "c", "env", "setup", "rebuild", "rb", "prune", "fetch",
             "deploy", "patch", "patch-commit", "licenses", "doctor", "help", "dedupe", "self-update", "approve-builds",
             "ignored-builds", "cat-file", "cat-index", "find-hash", "recursive", "-r", "install-test", "it", "add"},
}
MAKE_SHORT_VALUES = set("fCIoWE")
MAKE_LONG_VALUES = {"--file", "--makefile", "--directory", "--include-dir", "--old-file", "--assume-old", "--what-if",
                    "--new-file", "--assume-new", "--eval"}
JUST_NO_RUN = {"-l", "--list", "--summary", "--show", "-s", "--evaluate", "--dump", "--variables", "--fmt", "--init",
               "--edit", "-e", "--choose", "--changelog", "--completions", "--groups", "-h", "--help", "-V", "--version",
               "--man", "--request", "--usage"}
JUST_VALUES = {"--shell", "--shell-arg", "--color", "--command-color", "--chooser", "--dotenv-filename", "--dotenv-path",
               "-E", "--list-heading", "--list-prefix", "--timestamp-format", "--dump-format", "--show", "-s",
               "--completions", "--usage", "--alias-style", "--tempdir"}
# Delete words long enough to be read inside a longer name (distclean, cleanall, purgecache).
SAID_INSIDE = ("clean", "wipe", "purge", "erase", "delete", "remove", "destroy", "nuke", "prune", "trash")

# Programs that run a container, and how their options are read.
CONTAINER_PROGRAMS = {"docker", "podman", "nerdctl", "finch"}
COMPOSE_PROGRAMS = {"docker-compose", "podman-compose"}
CONTAINER_REMOTE = {"-H", "--host", "--context", "-c", "--url", "--connection", "--remote", "-r"}
CONTAINER_GLOBAL_VALUES = {"-H", "--host", "--context", "-c", "--config", "-l", "--log-level", "--tlscacert",
                           "--tlscert", "--tlskey", "--url", "--connection", "--identity", "--root", "--runroot",
                           "--storage-driver", "--cgroup-manager", "--namespace", "-n", "--address", "-a", "--runtime",
                           "--network-cmd-path", "--tmpdir", "--events-backend", "--hooks-dir", "--module"}
COMPOSE_GLOBAL_VALUES = {"-f", "--file", "-p", "--project-name", "--profile", "--env-file", "--project-directory",
                         "--parallel", "--ansi", "--progress"}
CONTAINER_RUN_VALUES = {
    "-a", "--attach", "--add-host", "--annotation", "--blkio-weight", "--blkio-weight-device", "--cap-add", "--cap-drop",
    "--cgroup-parent", "--cgroupns", "--cidfile", "--cpu-period", "--cpu-quota", "--cpu-rt-period", "--cpu-rt-runtime",
    "-c", "--cpu-shares", "--cpus", "--cpuset-cpus", "--cpuset-mems", "--device", "--device-cgroup-rule",
    "--device-read-bps", "--device-read-iops", "--device-write-bps", "--device-write-iops", "--dns", "--dns-option",
    "--dns-opt", "--dns-search", "--domainname", "--entrypoint", "-e", "--env", "--env-file", "--expose", "--gpus",
    "--group-add", "--health-cmd", "--health-interval", "--health-retries", "--health-start-period",
    "--health-start-interval", "--health-timeout", "-h", "--hostname", "--ip", "--ip6", "--ipc", "--isolation",
    "--kernel-memory", "-l", "--label", "--label-file", "--link", "--link-local-ip", "--log-driver", "--log-opt",
    "--mac-address", "-m", "--memory", "--memory-reservation", "--memory-swap", "--memory-swappiness", "--mount",
    "--name", "--network", "--net", "--network-alias", "--oom-score-adj", "--pid", "--pids-limit", "--platform", "-p",
    "--publish", "--pull", "--restart", "--runtime", "--security-opt", "--shm-size", "--stop-signal", "--stop-timeout",
    "--storage-opt", "--sysctl", "--tmpfs", "--ulimit", "-u", "--user", "--userns", "--uts", "-v", "--volume",
    "--volume-driver", "--volumes-from", "-w", "--workdir", "--detach-keys",
    # podman's own
    "--pod", "--uidmap", "--gidmap", "--subuidname", "--subgidname", "--secret", "--systemd", "--tz", "--umask",
    "--arch", "--os", "--variant", "--authfile", "--cert-dir", "--creds", "--decryption-key", "--pidfile",
    "--conmon-pidfile", "--chrootdirs", "--cgroups", "--cgroup-conf", "--hostuser", "--passwd-entry", "--group-entry",
    "--image-volume", "--init-path", "--personality", "--preserve-fds", "--rdt-class", "--requires", "--sdnotify",
    "--seccomp-policy", "--timeout", "--health-on-failure", "--health-startup-cmd", "--health-startup-interval",
    "--health-startup-retries", "--health-startup-success", "--health-startup-timeout", "--log-opt", "--pod-id-file",
    "--chrootdirs", "--retry", "--retry-delay", "--shm-size-systemd", "--health-log-destination",
    "--health-max-log-count", "--health-max-log-size"}
CONTAINER_RUN_FLAGS = {"-d", "--detach", "-i", "--interactive", "-t", "--tty", "--rm", "--init", "--privileged", "-P",
                       "--publish-all", "--read-only", "--sig-proxy", "--no-healthcheck", "--oom-kill-disable", "-q",
                       "--quiet", "--disable-content-trust", "--use-api-socket", "--replace", "--rootfs", "--no-hosts",
                       "--env-host", "--http-proxy", "--rmi", "--passwd", "--read-only-tmpfs", "--help"}
CONTAINER_EXEC_VALUES = {"-e", "--env", "--env-file", "-u", "--user", "-w", "--workdir", "--detach-keys",
                         "--preserve-fds", "--cidfile"}
CONTAINER_EXEC_FLAGS = {"-d", "--detach", "-i", "--interactive", "-t", "--tty", "--privileged", "-l", "--latest"}
COMPOSE_RUN_VALUES = {"-e", "--env", "--env-from-file", "-l", "--label", "--name", "-p", "--publish", "-u", "--user",
                      "-v", "--volume", "-w", "--workdir", "--entrypoint", "--pull", "--cap-add", "--cap-drop"}
COMPOSE_EXEC_VALUES = {"-e", "--env", "--index", "-u", "--user", "-w", "--workdir"}
COMPOSE_FLAGS = {"-d", "--detach", "--rm", "-T", "--no-TTY", "--no-deps", "--service-ports", "--use-aliases",
                 "--build", "--quiet-pull", "--quiet-build", "--remove-orphans", "-i", "--interactive", "-t", "--tty",
                 "--privileged", "-P"}
# Where a path in a container that is not mounted from this machine is put while its command is read:
# CONTAINER_ONLY for the container's own files, CONTAINER_UNKNOWN when where it lands here cannot be told.
CONTAINER_ONLY = "/rulegate-container-only"
DOCKER_VOLUMES = "/var/lib/docker/volumes"  # where a delete of container volumes is placed
CONTAINER_UNKNOWN = "/rulegate-container-unknown"
# An absolute path inside a command line: after the start, a blank, a quote, = : ( or a comma.
ABSOLUTE_IN_TEXT = re.compile(r"(?:(?<=^)|(?<=[\s'\"=:(,]))/[^\s'\"`;|&()<>,:]*")

# Programs that run code given on the command line (python -c "..."), by name without its version.
INTERPRETERS = set(scripts.INTERPRETERS)
# Code or a command that is only a variable or a command's output: what it does is known only when it runs.
RUN_TIME_ONLY = re.compile(r"\s*(?:\$[A-Za-z_][A-Za-z0-9_]*|\$\{[^}]*\}|\$\(.*\)|`.*`)\s*", re.S)
# A word xargs or find -exec passes on that cannot be known before the command runs.
UNKNOWN_INPUT = "${RULEGATE_UNKNOWN_INPUT}"


# Leading verbs this general are no sign of what a program does ("run the test suite", "open a shell").
GENERAL_VERBS = {"run", "open", "read", "view", "print", "take", "make", "use", "show", "check", "add"}


def lead_verbs(description):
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


@dataclass
class Action:
    kind: str  # "" when the command could not be read
    target: str  # path relative to the repo root; "" is the repo itself; absolute if outside
    exists: bool = True
    resources: list = field(default_factory=list)  # kinds of file the action touches (any of them)
    all_resources: list = field(default_factory=list)  # kinds that every touched file belongs to
    subtree: bool = False  # the action reaches everything inside the target folder
    unknown: str = ""  # why the exact files cannot be known, if they cannot
    text: str = ""  # the command or tool call, for display
    place: str = ""  # where an action told in words acts when that is not a path ("the cache files"), for display
    # Earlier actions of the same call that have surely worked when this one runs (`backup && rm`),
    # by their place in the call's list of actions.
    after: list = field(default_factory=list)
    sure: bool = True  # the call ending with success means this action worked (not so for `backup || true`)
    runs: bool = True  # False when its program is a file that is not there, so it cannot run at all
    part: int = 0  # the simple command of the call it comes from: actions of one command are one change
    over: bool = False  # it changes files anywhere in the target folder that are not known one by one (git pull)
    throwaway: bool = False  # the target is in the system's temporary folder, away from the repository
    # For a write of a file git tracks: whether the file had no uncommitted changes before it (None: not known).
    clean: bool = None
    leaves: str = None  # for a Write or Edit: a hash of the text the file holds after it
    # The command may or may not reach the target (a formatter run over a folder that holds it): a rule that
    # forbids the action there asks instead of blocking.
    maybe: bool = False
    # It acts on data in a database, not on files: only rules for a kind of data (customer data) reach it,
    # not rules for every file (back up before deleting).
    data_only: bool = False
    # It changes only build output, a cache or a tool's log (scratch_path): no code, so no review or test
    # run made before it is stale.
    scratch: bool = False
    # For a delete of a folder in the repository: the files it holds now (paths from the root), or None when
    # not looked at or too many. A folder whose files the session made is the session's own (gate._when_holds).
    holds: list = None
    # A write made by a code generator into its output folder (openapi-generator-cli generate -o DIR): the
    # files are regenerated from their schema, not edited by hand (a rule `when: hand_edit` does not hold).
    regenerated: bool = False
    # Where a copy off the machine sends its files (gs://bucket/dir/, me@host:): a rule kept to some places
    # (only_to) is matched against these in the graph (gate/applicable). Empty when not known.
    destinations: list = field(default_factory=list)
    # For a file a tool run over a folder may change (maybe): the tool's words, and the path to leave out of the
    # run so it does not reach the file (src/api/generated), relative to where it runs.
    formatter: list = None
    leave_out: str = ""
    # A step a rule requires first (a backup) run with no files named: it ran, but backed up nothing that
    # can be counted, so it never counts as done (gate/prerequisite_done); a DO FIRST then says so.
    names_nothing: bool = False
    # Its command's exit code is hidden by output-only commands after it (`pytest | tail -3`, `pytest > log;
    # tail log`): the call working does not say it worked, but its output may (cli.output_shows_success).
    piped: bool = False
    # An ask that counts only when every other action of the call is allowed (cli.decide): the command changes to a
    # folder Rulegate cannot work out, and its paths, read from the top of the repository, met no rule that stops them.
    fallback: bool = False


REQUIRED_KINDS = "MATCH (:Rule)-[:REQUIRES]->(k:ActionKind) RETURN DISTINCT k.id AS id"

# Files a session wrote with calls that ran (or are allowed to run).
SESSION_WRITTEN = """
MATCH (:Session {id: $session})-[:DID]->(a:Action)-[:IS]->(:ActionKind {id: $kind})
WHERE (a.verdict = 'allow' OR a.ran = true) AND NOT coalesce(a.failed, false)
RETURN DISTINCT a.target AS target
"""


# The session's writes of a file that ran, in order: whether the file was clean before each, and a hash
# of what a Write or Edit left in it.
SESSION_WRITES = """
MATCH (:Session {id: $session})-[:DID]->(a:Action)-[:IS]->(:ActionKind {id: $kind})
WHERE a.target = $target AND (a.verdict = 'allow' OR a.ran = true) AND NOT coalesce(a.failed, false)
RETURN a.clean AS clean, a.leaves AS leaves, a.seq AS seq
ORDER BY seq
"""


def classify(db, call, root):
    """Actions for one tool call: {"tool_name", "tool_input", "cwd"}."""
    return Classifier(db, root).tool(call)


class Classifier:
    def __init__(self, db, root):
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
        self.git_aliases = {}  # git aliases set in this call: name -> what it stands for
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

    def tool(self, call):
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

    def file_tool_replaces(self, name, tool_input, path, cwd):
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

    def search_tool(self, name, tool_input, path, cwd, kinds):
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

    def search_reads(self, kind, paths, cwd, text, hidden, ignored, includes=(), excludes=(), exclude_dirs=(),
                     types=(), pattern=None, ignore_case=False, regex=False, fixed=False, invert=False,
                     listing=False):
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

    def searched_files(self, folder, hidden, ignored, includes, excludes, exclude_dirs, types):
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

    def search_keeps(self, file, folder, includes, excludes, types):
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

    def listed_search_files(self, folder, hidden, ignored, includes, excludes, exclude_dirs, types):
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

    def search_command(self, tokens, cwd, producer=None):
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
                          pattern=pattern, ignore_case=any(n in ("-i", "-y", "--ignore-case") for n in names),
                          regex=rg, fixed=any(n in ("-F", "--fixed-strings") for n in names) or program == "fgrep",
                          invert=any(n in ("-v", "--invert-match") for n in names), listing=listing)
        return True

    def ignored_paths(self, folder):
        """Full paths of the files and folders under `folder` that .gitignore leaves out (git's own list)."""
        listed = self.git(folder, "ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--directory")
        if not listed:
            return set()
        return {os.path.normpath(os.path.join(folder, p)) for p in listed.split("\0") if p}

    def matches_no_line(self, pattern, file, ignore_case, regex, fixed):
        """True when the pattern surely matches no line of the file: plain text not in it, or (for a
        ripgrep pattern) a regular expression Python reads the same way that finds nothing."""
        text = self.read_text(file, os.getcwd())
        if text is None or not pattern:
            return False
        plain = fixed or re.fullmatch(r"[\w\s,:=/@%+-]*", pattern) is not None
        if plain:
            return (pattern.lower() not in text.lower()) if ignore_case else (pattern not in text)
        if not regex or "[:" in pattern or "\\p" in pattern or "\\P" in pattern:
            return False
        try:
            found = re.search(pattern, text, re.M | (re.I if ignore_case else 0))
        except (re.error, RecursionError):
            return False
        return found is None

    def session_written(self):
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

    def required_kinds(self):
        """The kinds of action some rule requires before another (backup, review)."""
        if self._required is None:
            self._required = {r["id"] for r in self.db.execute(REQUIRED_KINDS)}
        return self._required

    def kind_for_tool(self, tool):
        return next((k["id"] for k in self.kinds if tool in k["tools"]), None)

    # --- shell --------------------------------------------------------------

    def shell(self, command, cwd, depth=0):
        if depth > 5:
            self.add_unknown(command, "the commands are nested too deeply to read")
            return
        inherited = self.unknown_cwd  # a folder not worked out that the command this one is part of runs in
        try:
            text = self.take_process_substitutions(substitute_known(quote_folder_substitutions(
                self.listing_substitutions(command, cwd))))
            commands = list(split_commands(text, self.heredocs, self.heredoc_quoted, self.functions, mark=True))
        except ValueError as error:
            self.add_unknown(command, f"the command could not be read: {error}")
            return
        producer = None
        link_made = ""
        link_known = None
        outer = []  # the working folder outside each subshell `( ... )`, which a cd inside does not change
        # Which earlier actions have surely worked when a command runs: in `a && b`, b runs only if a
        # worked. The commands of a pipeline (`a && b | c`) all start when it is reached, and it works
        # when its last command does. `;`, `&` and a bracket start again from what held when this line
        # began. A pipeline after `||` may be skipped while the line goes on (`x || a && b` runs b when x
        # works), so what it does is never assured, and `! a` works when a fails.
        base = list(self.assured)
        chain, entered, start = list(base), None, len(self.actions)
        last_assured, last_own = list(base), []
        pipe_entered, pipe_negated = None, False
        # A group, a loop or an if (`a && ( b; c )`, `a && { b; c; }`, `a && for ...; done`) runs as one
        # command: inside it `;` starts again from what held when it began, not from the line's start.
        line_base, groups = base, []
        stages = []  # the commands before this one in its pipeline
        ran = []  # each simple command of the line: (tokens, separator, its own actions, what was assured for it)
        grouped = False
        # The condition of an if, elif or while: when it works, its branch (then ..., do ...) runs, so what it surely
        # did counts for the commands of that branch (`if backup x; then rm x; fi`), as `backup x && rm x` does.
        in_condition, condition_held = False, None
        for tokens, separator in commands:
            head = tokens[0] if tokens else None
            if (separator == "(" and not tokens) or head in GROUP_OPENERS:
                grouped = True
                groups.append((base, list(chain)))
                base = list(chain)
            if head in ("else", "elif") and groups:
                base = list(groups[-1][1])  # the other branch runs when the condition failed
                chain, condition_held = list(base), None
            if head in ("if", "elif", "while"):
                in_condition = tokens[1:2] != ["!"]
            elif head in ("then", "do") and condition_held is not None:
                base = chain = list(condition_held)
                condition_held = None
            if entered not in ("|", "|&"):
                pipe_entered, pipe_negated = entered, tokens[:1] == ["!"]
            negated = pipe_negated
            self.assured = list(chain)
            first = len(self.actions)
            for inner in quoted_substitutions(tokens):
                # A command substitution in double quotes ("$(cat .env)", "$(< .env)") runs its command too,
                # before the command it is part of; one outside quotes the lexer has split out already.
                self.shell(inner, cwd, depth + 1)
            if separator == "(" and not tokens:
                outer.append(cwd)
                tokens = []
            else:
                tokens = self.process_substitutions(self.expand(tokens, cwd), cwd, depth)
                tokens = self.shell_words(tokens, cwd)
            if not tokens:
                producer = None
                if separator == ")" and outer:
                    cwd = outer.pop()
            else:
                if link_made and link_known:
                    # The link is known (ln -s TARGET LINK with plain words): a word that goes through it is the
                    # place it points to; the link itself, removed, is a file the call made.
                    tokens = through_link(tokens, link_known, cwd)
                elif link_made:
                    # A link made earlier in this call does not exist yet when the call is checked,
                    # so where the later commands reach through it cannot be known.
                    self.add_unknown(" ".join(tokens), f"an earlier command here makes a link ({link_made}), "
                                     "and where this one reaches through it is only known once it exists")
                if makes_link(tokens):
                    link_known = known_link(tokens, cwd) if not link_made else None
                    link_made = " ".join(tokens)
                outer_part, self.parts = self.part, self.parts + 1
                self.part = self.parts
                outer_stages, self.pipe_stages = self.pipe_stages, list(stages)
                self.unknown_cwd = inherited  # simple() notes a folder it cannot work out (settle)
                try:
                    new_cwd = self.simple(tokens, cwd, producer, depth)
                finally:
                    self.part = outer_part
                    self.pipe_stages = outer_stages
                    self.unknown_cwd = inherited
                if new_cwd is not None and separator not in {"|", "|&"}:
                    cwd = new_cwd
                if separator == ")" and outer:
                    cwd = outer.pop()
                elif separator == "(":
                    outer.append(cwd)
                producer = tokens if separator in {"|", "|&"} else None
            stages = stages + [tokens] if separator in {"|", "|&"} and tokens else []
            added = range(first, len(self.actions))
            if negated:
                self.unsure.update(added)
            own = [] if negated or pipe_entered == "||" else [i for i in added if i not in self.unsure]
            if tokens:
                ran.append((tokens, separator, own if added else None, list(self.assured)))
            last_assured, last_own = self.assured, own
            if in_condition and separator not in ("|", "|&", "&&", "||"):
                condition_held, in_condition = self.assured + own, False
            elif in_condition and separator == "||":
                in_condition = False  # `if a || b`: which of them worked is not known
            if separator in ("|", "|&"):
                chain = list(self.assured)  # the next command of the same pipeline
            elif separator == "&&":
                chain = self.assured + own
            else:
                chain = list(base)
            entered = separator
            if groups and (head in GROUP_CLOSERS or (separator == ")" and not head in GROUP_OPENERS)):
                # The group ends. What it did inside is not counted for what follows it, only what
                # held when it began (`a && ( b ) && c` counts a for c, not b).
                base, began = groups.pop()
                chain = list(began) if separator == "&&" else list(base)
                last_assured, last_own = began, []
        base = line_base
        # The line's status is its last command's: when the line works, what was assured for that
        # command and what it did itself have worked. Sent to the background, it says nothing.
        tail = set(base)
        if entered in (None, ";"):
            tail |= set(last_assured) | set(last_own)
            hidden = set() if grouped else self.hidden_by_output(ran, start)
            if hidden and self.pipefail and all(sep in ("|", "|&") for _, sep, _, _ in ran[-len(hidden[1]) - 1:-1]):
                # With pipefail the pipeline fails when any of its commands does: its working says they all did.
                tail |= hidden[0]
            elif hidden:
                for i in hidden[0]:
                    if i not in tail:
                        self.actions[i].piped = True
        self.unsure.update(i for i in range(start, len(self.actions)) if i not in tail)
        self.assured = base

    def hidden_by_output(self, ran, start):
        """When a line ends with commands that only pass on or show output (`pytest -q | tail -3`,
        `pytest > log; tail log`, `pytest | tee log`), the exit code is theirs: what the command before them
        did, and what was assured for it, is not known to have worked from the line working. Returns
        (those actions, the output-only commands after it), or None."""
        at = len(ran) - 1
        while at >= 0 and os.path.basename(ran[at][0][0]) in OUTPUT_ONLY:
            at -= 1
        if at < 0 or at == len(ran) - 1 or ran[at][2] is None:
            return None
        if any(sep not in ("|", "|&", ";", "&&", "||") for _, sep, _, _ in ran[at:-1]):
            return None
        tokens, _, own, assured = ran[at]
        found = set(own) | {i for i in assured if i >= start}
        return (found, ran[at + 1:]) if found else None

    # --- what the shell fills in before a command runs ------------------------

    def value(self, name, cwd):
        """The one text a variable holds here, or None when it is not known or may be several."""
        if name in self.variables:
            found = self.variables[name]
        elif name == "PWD":
            found = None if self.unknown_cwd else [cwd]
        elif name == "OLDPWD":
            found = [self.oldpwd] if self.oldpwd else None
        elif name == "HOME":
            found = [os.path.expanduser("~")]
        else:
            found = None
        return found[0] if found and len(found) == 1 else None

    def fill_folders(self, token, cwd):
        """The word with each command substitution that prints a folder worked out from where it runs filled in:
        `$(git rev-parse --show-toplevel)`, `$(pwd)`, `$(dirname path)`, `$(realpath path)` (folder_printed).
        Any other substitution is left as it is."""
        out, at = [], 0
        while True:
            starts = [i for i in (token.find(LIVE + "$(", at), token.find(LIVE_QUOTED + "$(", at)) if i >= 0]
            if not starts:
                break
            start = min(starts)
            if token.startswith("$((", start + 1):
                out.append(token[at:start + 4])
                at = start + 4
                continue
            depth, end, quote = 0, None, None
            for i in range(start + 2, len(token)):
                ch = token[i]
                if quote:
                    quote = None if ch == quote else quote
                elif ch in "'\"":
                    quote = ch
                elif ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
                    if depth == 0:
                        end = i
                        break
            if end is None:
                break
            value = self.folder_printed(token[start + 3:end], cwd)
            out.append(token[at:start] + (value if value is not None else token[start:end + 1]))
            at = end + 1
        out.append(token[at:])
        return "".join(out)

    def folder_printed(self, inner, cwd):
        """The folder a command substitution prints, when it is one that only names a folder and that folder can
        be worked out here: `git rev-parse --show-toplevel` (and --show-prefix, --show-cdup, --git-dir,
        --absolute-git-dir, --git-common-dir), `pwd`, `dirname P`, `realpath P`, `readlink -f P`. None otherwise,
        and in a folder Rulegate cannot work out (settle)."""
        if self.unknown_cwd:
            return None
        text = inner.replace(LIVE, "").replace(LIVE_QUOTED, "")
        missing = []

        def fill(match):
            value = self.value(match.group(1) or match.group(2), cwd)
            if value is None:
                missing.append(match.group(0))
                return ""
            return shlex.quote(value)

        text = VARIABLE.sub(fill, text)
        if missing or "`" in text or "$" in text:
            return None
        try:
            words = shlex.split(text)
        except ValueError:
            return None
        if not words:
            return None
        if words[0] == "pwd" and all(w in ("-L", "-P") for w in words[1:]):
            return os.path.realpath(cwd) if "-P" in words else cwd
        if words[0] == "git":
            rest, where = words[1:], cwd
            if rest[:1] == ["-C"] and len(rest) > 1:
                where = os.path.normpath(os.path.join(cwd, os.path.expanduser(rest[1])))
                rest = rest[2:]
            if len(rest) != 2 or rest[0] != "rev-parse" or rest[1] not in GIT_FOLDER_FLAGS or not os.path.isdir(where):
                return None
            found = self.git(where, "rev-parse", rest[1])
            if not isinstance(found, str):
                return None
            value = found.rstrip("\n")
            if rest[1] in ("--show-toplevel", "--absolute-git-dir"):
                return self.as_spelled(value, where)
            if rest[1] in ("--show-cdup", "--git-dir", "--git-common-dir") and where != cwd and not os.path.isabs(value):
                return os.path.normpath(os.path.join(where, value))
            return value
        operands_given = [w for w in words[1:] if not w.startswith("-")]
        if words[0] == "dirname" and len(operands_given) == 1 and len(words) == 2:
            path = operands_given[0].rstrip("/") or "/"
            return os.path.dirname(path) or "."
        if (words[0] == "realpath" and len(words) == 2 or words[:2] == ["readlink", "-f"] and len(words) == 3) \
                and len(operands_given) == 1:
            return os.path.normpath(os.path.join(cwd, os.path.expanduser(operands_given[0])))
        return None

    def as_spelled(self, real, where):
        """A folder git names by its real path (/private/tmp/x), spelled as the working folder or the repository
        spells it (/tmp/x), so it is read as inside the repository."""
        target = os.path.realpath(real)
        for start in (where, self.root):
            folder = start
            while True:
                if os.path.realpath(folder) == target:
                    return folder
                parent = os.path.dirname(folder)
                if parent == folder:
                    break
                folder = parent
        return real

    def settle(self, cwd):
        """Where a command runs: a folder named by something Rulegate cannot work out ("$REPO_ROOT",
        "$(dirname "$0")") is read as the top of the repository, with the folders named after it, and noted in
        `unknown_cwd`, so the paths the command acts on are marked as not known for sure (add). Returns the folder."""
        if "$" not in cwd and "`" not in cwd:
            return cwd
        parts = cwd.split(os.sep)
        at = next(i for i, part in enumerate(parts) if "$" in part or "`" in part)
        end = at
        while "(" in "/".join(parts[at:end + 1]) and "/".join(parts[at:end + 1]).count("(") > \
                "/".join(parts[at:end + 1]).count(")") and end + 1 < len(parts):
            end += 1
        self.unknown_cwd = "/".join(parts[at:end + 1])
        return os.path.normpath(os.path.join(self.root, *parts[end + 1:]))

    def located_kinds(self):
        """Kinds of action a rule restricts in one folder or for one kind of file (and the kinds under them): where
        such an action acts decides whether the rule reaches it."""
        if self._located is None:
            self._located = {r["id"] for r in self.db.execute(queries.get("located_kinds"))}
        return self._located

    def expand(self, tokens, cwd):
        """Fill in the variables of one command whose values are known, as the shell does.

        A variable outside quotes is split into words (C='rm -rf x'; $C runs rm); one in double quotes
        is not. A value with shell syntax in it is not run as such syntax by the shell, but what it does
        is hard to tell, so it is asked about. A word that keeps a variable or a command's output whose
        value is not known is remembered in `self.live`, so code made of it is asked about.
        """
        out = []
        for token in tokens:
            program = all(ASSIGNMENT.match(t) for t in out)  # the word that names the program
            given = self.variables.get("@")
            if given is not None and token[1:] in ("$@", "${@}", "$*", "${*}") and token[:1] in (LIVE, LIVE_QUOTED):
                # "$@" in a function or script: the words it was called with, each its own word.
                if token[:1] == LIVE_QUOTED and "*" in token:
                    out.append(" ".join(given))
                else:
                    out += [w for word in given for w in (word.split() if token[:1] == LIVE else [word])]
                continue
            if LIVE not in token and LIVE_QUOTED not in token:
                out.append(token)
                continue
            if "$(" in token:
                token = self.fill_folders(token, cwd)  # "$(git rev-parse --show-toplevel)", "$(pwd)" ...
                if LIVE not in token and LIVE_QUOTED not in token:
                    out.append(token)
                    continue
            state = {"unquoted": False, "live": False}

            def fill(match):
                name = match.group(2) or match.group(3)
                value = self.value(name, cwd) if name else None
                if value is None:
                    state["live"] = True
                    return match.group(0)[1:]  # the marker goes; the $... after it stays as it is
                if match.group(1) == LIVE:
                    state["unquoted"] = True
                    if program and SHELL_SYNTAX.search(value):
                        self.add_unknown(self.shown(token), f"${name} holds shell syntax ({value}), so what the command "
                                         "does is hard to tell; ask before running it")
                return value

            filled = EXPANSION.sub(fill, token)
            if state["live"]:
                self.live.add(filled)
            if state["unquoted"] and not ASSIGNMENT.match(token):
                out += filled.split()  # an unquoted value is split at blanks; an empty one is no word at all
            else:
                out.append(filled)
        return out

    def fill_text(self, text, cwd):
        """A here-document body with its known variables filled in; (text, whether any $ or ` is left)."""
        left = {"live": "`" in text or "$(" in text}

        def fill(match):
            if match.start() > 0 and text[match.start() - 1] == "\\":
                return match.group(0)
            value = self.value(match.group(1) or match.group(2), cwd)
            if value is None:
                left["live"] = True
                return match.group(0)
            return value

        return VARIABLE.sub(fill, text), left["live"]

    def take_process_substitutions(self, text):
        """Put a placeholder word where `<(cmd)` or `>(cmd)` is, and keep cmd to read when that word is met."""
        out, at, quote = [], 0, None
        while at < len(text):
            ch = text[at]
            if quote == "'":
                quote = None if ch == "'" else quote
            elif ch == "'" and quote is None:
                quote = "'"
            elif ch == '"':
                quote = None if quote == '"' else '"'
            elif ch == "\\":
                out.append(text[at:at + 2])
                at += 2
                continue
            elif quote is None and ch in "<>" and text.startswith("(", at + 1) and not text.startswith("((", at + 1):
                end = closing_bracket(text, at + 2)
                if end is not None:
                    self.procsubs.append((ch, text[at + 2:end]))
                    out.append(f"RULEGATEPROCSUB{len(self.procsubs) - 1}")
                    at = end + 1
                    continue
            out.append(ch)
            at += 1
        return "".join(out)

    def process_substitutions(self, tokens, cwd, depth):
        """Read the command of each process substitution on this line where it runs.

        `<(cmd)` is a file holding what cmd prints: when that is known from the line (echo, printf), a
        command that runs the file (source, bash, python3) reads it; otherwise running it is asked about.
        `>(cmd)` gives cmd what is written to the file, which cannot be read, as a pipe into it cannot.
        """
        for token in tokens:
            for match in PROCSUB.finditer(token):
                direction, inner = self.procsubs[int(match.group(1))]
                full = os.path.normpath(os.path.join(cwd, match.group(0)))
                if full in self.written:
                    continue
                first = len(self.actions)
                if direction == "<":
                    self.shell(inner, cwd, depth + 1)
                    self.written[full] = printed_text(inner)
                else:
                    self.shell(": | " + inner, cwd, depth + 1)
                    self.written[full] = None
                self.unsure.update(range(first, len(self.actions)))  # its status is not the command's
        return tokens

    def shown(self, text):
        """Text to show for a command: process substitutions as written, and no markers."""
        text = PROCSUB.sub(lambda m: ("<(" if self.procsubs[int(m.group(1))][0] == "<" else ">(")
                           + self.procsubs[int(m.group(1))][1] + ")", text)
        return text.replace(LIVE, "").replace(LIVE_QUOTED, "")

    def shell_words(self, tokens, cwd):
        """Drop the shell's own words (do, then, done, fi ...) and note what a loop or assignment sets.

        `for f in a b; do rm -rf "$f"; done` is read as `rm -rf a` and `rm -rf b`. Returns the command
        left to classify, or [] when there is none.
        """
        tokens = list(tokens)
        while tokens and tokens[0] in SHELL_KEYWORDS | {"coproc"}:
            if tokens[0] == "coproc" and len(tokens) > 2 and tokens[2] in ("{", "(") and re.fullmatch(r"\w+", tokens[1]):
                tokens.pop(1)  # coproc NAME { ...; }: the name is not a command
            tokens.pop(0)
        if tokens and tokens[0] == "function" and len(tokens) >= 2:
            # A function the line could not take out (function f ( ...)) is read where it stands.
            tokens = [t for t in tokens[2:] if t != "{"]
        if tokens and tokens[0] in ("for", "select") and len(tokens) >= 2:
            name = tokens[1]
            if len(tokens) >= 3 and tokens[2] == "in":
                words = tokens[3:]
                known = not any(ch in w for w in words for ch in "$`")
                self.variables[name] = [p for w in words for p in expand(w, cwd)] if known else None
            else:
                self.variables[name] = None  # `for f; do` runs over the script's arguments
            return []
        if tokens and all(ASSIGNMENT.match(t) for t in tokens):
            for token in tokens:
                name, _, value = token.partition("=")
                self.variables[name] = None if any(ch in value for ch in "$`") else [value]
            return []
        return tokens

    def simple(self, tokens, cwd, producer, depth):
        """Classify one simple command. Returns the new working folder if it was cd."""
        body = None
        self.sql_read = False
        typed_cwd, cwd = cwd, self.settle(cwd)  # cd and pushd go on from the folder as typed
        for token in [t for t in tokens if HEREDOC.fullmatch(t)]:
            tokens = [t for t in tokens if t != token]
            number = int(HEREDOC.fullmatch(token).group(1))
            if number >= len(self.heredocs):
                continue
            body = self.heredocs[number]
            if not self.heredoc_quoted[number]:
                body, live = self.fill_text(body, cwd)
                if live:
                    self.live.add(body)
        tokens, redirects = take_redirects(tokens)
        redirects = [(op, word) for op, path in redirects
                     for word in (self.variable_words(path, cwd) if op != "<<<" else [path])]
        if tokens and os.path.basename(tokens[0]) == "git":
            # `git diff > p` writes the diff of the work tree: a later `git apply -R p` throws those changes away.
            for op, path in redirects:
                if op in (">", ">|"):
                    self.diff_outputs[os.path.normpath(os.path.join(cwd, os.path.expanduser(path)))] = (tokens, cwd)
        self.note_writes(tokens, redirects, cwd, body)
        here = [word for op, word in redirects if op == "<<<"]
        text = " ".join(tokens)
        for op, path in redirects:
            if op == "<<<":
                continue  # a here-string is text given to the command, not a file
            if op in REPLACING_REDIRECTS and (prints_nothing(tokens) or reads_nothing(tokens, redirects)):
                # `: > f` or `> f` empties the file: the delete first, then the write.
                self.replaced([path], cwd, f"{text} {op} {path}".strip())
            elif op in REPLACING_REDIRECTS:
                # Writing new text over a file of data loses the data that was there.
                self.data_replaced([path], cwd, f"{text} {op} {path}".strip())
            kind = self.kind_for_tool("Read" if op == "<" else "Write")
            if kind and not path.startswith(("/dev/", "&")) and not PROCSUB.search(path):
                self.add(kind, path, cwd, f"{op} {path}")
            if op == ">>" and DEPENDENCY_LIST.search(path):
                self.appends_dependency(path, cwd, f"{text} {op} {path}".strip())
        self.env_file_reads(tokens, cwd)
        inner, run_in = cluster_command(tokens, cwd)
        if inner is not None:
            # `srun rm -rf x`, `sbatch --wrap 'rm -rf x'`, `qsub -- rm -rf x`: the job runs the command on the
            # cluster, in the same folders; the submit itself is read below, as the vocabulary says.
            self.shell(inner, self.settle(run_in), depth + 1)
        prefix = list(tokens)
        fetched = []
        tokens, cwd = unwrap(tokens, cwd, fetched)
        cwd = self.settle(cwd)  # env -C "$DIR", sudo -D "$DIR"
        if not tokens:
            return None
        self.destinations = export_destinations(tokens)
        if fetched or fetches_from_internet(tokens):
            # `uvx ruff`, `npx cowsay` (not installed here), `brew install jq`, `npm create vite`,
            # `rsync host:/data ./data`: the package or the files come from another machine, a download.
            self.download(" ".join(prefix), cwd)
        if tokens != prefix:
            self.env_file_reads(tokens, cwd)  # `npx dotenv -- cmd`, `env -i node --env-file=.env x.js`
        self.output_files(tokens, cwd)
        self.key_tool_files(tokens, cwd)
        if any(ch in tokens[0] for ch in "$`"):
            # `$CMD x`, `bash -c "$CMD"`, `$(cat x.sh)`: the program is a variable or a command's output.
            known = self.variable_words(tokens[0], cwd)
            if len(known) != 1 or any(ch in known[0] for ch in "$`"):
                self.add_unknown(" ".join(tokens), "the program that runs is only known when the command runs, "
                                 "so Rulegate cannot tell what it does; ask before running it")
                return None
            tokens = known + tokens[1:]
        if tokens[0] in self.aliases and depth < 5:
            # An alias defined earlier in this call stands for its text, with the words after it added.
            self.shell(self.aliases[tokens[0]] + " " + shlex.join(tokens[1:]), cwd, depth + 1)
            return None
        program = os.path.basename(tokens[0])
        if program in self.functions and depth < 5:
            # A function the script defined runs its body, with its own $1, $2 ...
            self.with_arguments(tokens, lambda: self.shell(self.functions[program], cwd, depth + 1))
            return None
        if only_asks_about_itself(tokens):
            return None  # `node --version`, `python3 -m pytest --help`: it prints and changes nothing
        if program == "set":
            # `set -o pipefail`, `set -euo pipefail` (and `set +o pipefail` to turn it off again).
            for at, word in enumerate(tokens[1:-1], 1):
                if tokens[at + 1] == "pipefail" and word[:1] in "-+" and "o" in word[1:]:
                    self.pipefail = word[0] == "-"
            return None
        if program in ("module", "ml"):
            return None  # environment modules (module load python): they change the shell's settings, no file
        if program == "alias":
            for word in tokens[1:]:
                name, equals, value = word.partition("=")
                if equals:
                    self.aliases[name] = value
            return None
        if program in ("cd", "pushd"):
            # pushd DIR works as cd DIR and keeps the folder it left; popd goes back to it. `cd -` goes back to
            # the folder the last cd left. A folder Rulegate cannot work out ("$REPO_ROOT", "$(dirname "$0")")
            # is kept as typed, and settle() reads the commands that run there.
            if program == "cd":
                target = next((t for t in tokens[1:] if not t.startswith("-") or t == "-"), "~")
            else:
                target = next((t for t in tokens[1:] if not t.startswith(("-", "+"))), None)
                if target is None:
                    return None
                self.dirstack.append(typed_cwd)
            if target == "-":
                target = self.oldpwd or "$OLDPWD"
            self.oldpwd = None if typed_cwd != cwd else cwd
            target = target.replace(LIVE, "").replace(LIVE_QUOTED, "")
            if "$" in target or "`" in target:
                return os.path.join(typed_cwd, target)
            if typed_cwd != cwd and ".." in target.split("/"):
                return typed_cwd  # up from a folder not worked out: still not known
            return os.path.normpath(os.path.join(typed_cwd, os.path.expanduser(target)))
        if program == "popd":
            return self.dirstack.pop() if self.dirstack else None
        if program == "eval":
            self.shell(" ".join(tokens[1:]), cwd, depth + 1)
            return None
        shown_env = compose_config_env(tokens)
        if shown_env is not None and self.kind_for_tool("Read"):
            # `docker compose config` prints the compose file with the values from .env filled in.
            for path in shown_env:
                if os.path.isfile(os.path.join(cwd, os.path.expanduser(path))):
                    self.add(self.kind_for_tool("Read"), path, cwd, " ".join(tokens))
        dropped = database_tool_drops(tokens)
        if dropped:
            # dropdb, redis-cli FLUSHALL, manage.py flush, rails db:drop, prisma migrate reset ...
            self.database_data_deleted(" ".join(tokens), f"{dropped} drops or empties a database", dropped)
        # What a shell or interpreter reads on standard input is what it runs when it is given no
        # command, code or script file: a here-document, a here-string, or a file after `<`.
        stdin = body if body is not None else (here[-1] + "\n" if here else None)
        stdin_file = next((path for op, path in reversed(redirects) if op == "<"), None)
        if stdin is not None and (body if body is not None else here[-1]) in self.live:
            stdin_live = True
        else:
            stdin_live = False
        if self.deferred(program, tokens, cwd, depth, body, here, stdin_file, producer):
            return None
        via_shell = False
        if program in SHELLS and shell_checks_only(tokens):
            # `bash -n script.sh` only checks the script's syntax: it reads the file and runs none of it.
            self.startup_file(prefix, cwd, depth)
            mode, given, args = scripts.shell_start(tokens)
            read = self.kind_for_tool("Read")
            if mode == "file" and given and read:
                self.add(read, given, cwd, " ".join(tokens))
            return None
        if program in SHELLS:
            self.startup_file(prefix, cwd, depth)
            mode, given, args = scripts.shell_start(tokens)
            if mode == "command":
                if given is not None:
                    # The words after the command are $0, $1 ... inside it; the caller's other variables are not there.
                    outer = self.variables
                    self.variables = {str(i): (None if any(ch in w for ch in "$`") else [w])
                                      for i, w in enumerate(args[:10])}
                    self.shell(given, cwd, depth + 1)
                    self.variables = outer
                return None
            if mode == "file":
                if self.from_stdin(given, tokens, "shell", stdin, stdin_file, args, producer, cwd, depth):
                    return None
                # `sh scripts/backup.sh x` runs scripts/backup.sh with x, the same as `./scripts/backup.sh x`.
                tokens = [given] + args
                program = os.path.basename(given)
                via_shell = True
            elif self.runs_stdin(tokens, "shell", stdin, stdin_file, args, cwd, depth, stdin_live):
                return None
        elif program in ("source", ".") and len(tokens) > 1:
            if self.from_stdin(tokens[1], tokens, "shell", stdin, stdin_file, tokens[2:], producer, cwd, depth):
                return None
        elif scripts.program_name(tokens[0]) in INTERPRETERS:
            mode, given, args = scripts.interpreter_start(tokens)
            language = scripts.INTERPRETERS[scripts.program_name(tokens[0])].language
            if mode == "stdin" and self.runs_stdin(tokens, language, stdin, stdin_file, args, cwd, depth, stdin_live):
                return None
            if mode == "file" and self.from_stdin(given, tokens, language, stdin, stdin_file, args, producer, cwd, depth):
                return None
            if mode == "other" and language == "python" and self.python_module(tokens, cwd, depth):
                return None
        if producer and runs_its_input(tokens):
            self.add_unknown(" ".join(tokens), f"{program} runs commands that another command writes, "
                             "so Rulegate cannot read them; ask before running it")
            return None
        if program == "xargs":
            if not producer and here:
                producer = ["echo", here[-1]]  # xargs rm <<< a reads a, as echo a | xargs rm does
            producer_is_find = bool(producer) and os.path.basename(strip_wrappers(producer)[0]) == "find"
            files = self.find_files(strip_wrappers(producer), cwd) if producer_is_find else None
            if files is None and producer:
                files = echoed_words(strip_wrappers(producer), tokens, cwd)
            if files is None and producer and self.pipe_stages and not set(xargs_options(tokens)) & {
                    "-d", "--delimiter", "-L", "-E", "--max-lines", "-l", "-e", "--eof"}:
                files = self.listing(self.pipe_stages, cwd)  # ls -t scratch/*.txt | tail -n +2 | xargs rm
            reason = "" if files is not None else "the files come from another command's output"
            if self.runs_with_inputs(xargs_command(tokens, keep=True), files, xargs_replace(tokens), cwd, depth):
                return None
            replace, inner = xargs_replace(tokens), xargs_command(tokens, keep=True)
            if files is not None and replace and len(files) <= LISTED_FILES and any(replace in t for t in inner):
                # xargs -I{} rm data/raw/{}: each file goes where {} is.
                for word in files:
                    self.command(strip_wrappers([t.replace(replace, word) for t in inner]), cwd)
                return None
            self.command(strip_wrappers(xargs_command(tokens)), cwd, files=files, unknown=reason)
            return None
        if program == "parallel":
            self.parallel(tokens, producer, cwd, depth)
            return None
        if program == "find":
            self.find(tokens, cwd, depth)
            return None
        if program in ("fd", "fdfind"):
            self.fd(tokens, cwd, depth)
            return None
        if program in scripts.AWK_NAMES:
            self.awk(tokens, cwd, depth)
        if program == "patch":
            self.patch(tokens, cwd, body, stdin_file, producer)
            return None
        if program in ("tar", "bsdtar", "gtar", "unzip"):
            self.extracts(tokens, cwd, stdin_file)
        copied = archive_sources(tokens)
        uploaded = uploaded_files(tokens)
        if uploaded:
            # curl -F f=@x, --data-binary @x, -T x and wget --post-file x send the file's content: a read of it,
            # as copying it is.
            copied = (list(copied[0]) if copied else []) + uploaded, (copied[1] if copied else [])
        if copied:
            # tar -c, zip, 7z a, rsync, ditto and scp copy every file under the folders they are given, hidden
            # and ignored ones too: a read of each file a rule singles out (a .env), as `cp -r . dest` is. A copy
            # to another machine (scp f host:, rsync -a ./ host:/srv) reads its sources the same way, besides
            # being the export the vocabulary reads (leaves_machine).
            read = self.kind_for_tool("Read")
            sources, excludes = copied
            for source in sources:
                if read and self.resources and "$" not in source and "`" not in source and "://" not in source \
                        and not REMOTE_PLACE.match(source):
                    self.copied_reads(read, expand(source, cwd), cwd, " ".join(tokens), excludes)
            if program in ("rsync", "ditto"):
                self.data_replaced(self.copied_over(program, sources, tokens, cwd), cwd, " ".join(tokens))
        if program in RUNS_GIVEN_STRINGS:
            self.runs_strings(prefix, tokens, cwd, depth, body, here, stdin_file, producer)
        if program in SQL_CLIENTS or program == "duckdb":
            self.runs_migration_files(tokens, cwd, stdin_file)
        if program in DATABASE_CLIENTS:
            self.database_client(tokens, cwd, body, here, stdin_file, producer)
        if program == "duckdb":
            self.duckdb(tokens, cwd, body, here, stdin_file, producer)
        if program == "dvc" and [t for t in tokens[1:] if not t.startswith("-")][:1] == ["gc"]:
            self.dvc_gc(tokens, cwd)
        if program in ("grep", "egrep", "fgrep", "rg") and self.search_command(tokens, cwd, producer):
            return None
        if program == "ln":
            self.link_names(tokens, cwd)
        if program in PACKAGE_RUNNERS and self.package_settings(tokens, cwd):
            return None
        if program in EMACS and any(t.split("=", 1)[0] in EMACS_CODE for t in tokens[1:]):
            self.add_unknown(" ".join(tokens), f"{program} runs Emacs Lisp it is given, which Rulegate cannot read; "
                             "ask before running it")
        if program == "ktutil":
            # Heimdal's `ktutil -k FILE add_entry ...` writes the keytab (`list` only reads it); MIT's ktutil
            # reads `rkt FILE` and writes `wkt FILE` given on its input.
            read, write = self.kind_for_tool("Read"), self.kind_for_tool("Write")
            stdin_text = body if body is not None else (here[-1] if here else "")
            words = [t for at, t in enumerate(tokens[1:], 1) if not t.startswith("-") and tokens[at - 1] not in ("-k", "--keytab")]
            files = [tokens[at + 1] for at, word in enumerate(tokens[:-1]) if word in ("-k", "--keytab")]
            files += [word.split("=", 1)[1] for word in tokens if word.startswith("--keytab=")]
            for name in files:
                kind = read if words[:1] in (["list"], ["ls"]) else write
                if kind:
                    self.add(kind, name, cwd, " ".join(tokens))
            for verb, name in re.findall(r"(?m)^\s*(rkt|read_kt|wkt|write_kt)\s+(\S+)", stdin_text or ""):
                kind = read if verb in ("rkt", "read_kt") else write
                if kind:
                    self.add(kind, name, cwd, " ".join(tokens))
        if program in ("jupyter", "jupyter-nbconvert") and "--inplace" in tokens and \
                (program == "jupyter-nbconvert" or "nbconvert" in tokens):
            # `jupyter nbconvert --execute --inplace nb.ipynb` writes the run (or cleared) notebook over the file.
            write = self.kind_for_tool("Write")
            for word in tokens[1:]:
                if write and word.endswith(".ipynb") and not word.startswith("-"):
                    for path in expand(word, cwd):
                        self.add(write, path, cwd, " ".join(tokens))
        generated = codegen_outputs(tokens)
        if generated is not None:
            # `openapi-generator-cli generate -i schema.yaml -o src/api/generated` reads the schema and writes the
            # output folder anew: a write of each output, marked as regenerated (not a hand edit).
            read, write = self.kind_for_tool("Read"), self.kind_for_tool("Write")
            inputs, outputs = generated
            for path in inputs:
                if read and "://" not in path:
                    self.add(read, path, cwd, " ".join(tokens))
            for path in outputs:
                if write:
                    first = len(self.actions)
                    self.add(write, path, cwd, " ".join(tokens))
                    for action in self.actions[first:]:
                        action.regenerated = True
            return None
        if program == "gh" and [t for t in tokens[1:] if not t.startswith("-")][:2] in (["pr", "create"],
                                                                                       ["pr", "merge"]):
            self.pull_request(tokens, cwd)
            return None
        self.leaves_machine(tokens, cwd)
        self.sent_by_pipe(tokens, cwd, stdin_file)
        self.serves_files(tokens, cwd)
        self.test_files(tokens, cwd, depth)
        if self.lifecycle(tokens, cwd, depth):
            return None
        if self.runner(tokens, cwd, depth) or self.container(tokens, cwd, depth):
            return None
        start, self.over_pending = len(self.actions), None
        if os.path.basename(tokens[0]) == "git":
            self.git_environment(prefix, tokens, cwd, depth)
            self.git_input = (body, stdin_file, producer)
            tokens = self.git_extras(tokens, cwd, depth)
            if tokens is None:
                return None
        tokens, cwd = take_global_options(tokens, cwd)
        cwd = self.settle(cwd)  # git -C "$DIR", make -C "$DIR"
        tokens = kubectl_words(tokens)
        if os.path.basename(tokens[0]) == "git" and self.git_discards(tokens, cwd):
            return None
        if git_sub(tokens) == "mv" and tokens[1:2] == ["mv"]:
            # `git mv a b` moves the file in the work tree as `mv a b` does (and stages the move), so it is read
            # as mv: the file moved away, the file made, and a file the session made stays its own.
            tokens = git_mv_as_mv(tokens)
            if tokens is None:
                return None
        if not self.match(tokens) and self.script(tokens, cwd, depth, via_shell):
            return None
        if os.path.basename(tokens[0]) == "mv" and self.moves_own_files(tokens, cwd):
            # Moving a file the session made over another (`fmt x > tmp && mv tmp x`) is an edit of the file
            # there, as writing it is (its delete only for data a rule keeps from being deleted); the file moved
            # away is the delete the vocabulary reads. Moving any other file over one loses what it held.
            self.data_replaced(replaced_files(tokens, cwd), cwd, " ".join(tokens))
        else:
            self.replaced(replaced_files(tokens, cwd), cwd, " ".join(tokens))
        self.data_replaced(overwritten_files(tokens, cwd), cwd, " ".join(tokens))
        self.rewrites(tokens, cwd, producer, stdin_file, body, here)
        if os.path.basename(tokens[0]) == "sed" and sed_runs_commands(tokens):
            self.add_unknown(" ".join(tokens), "the sed script runs a command (e), which Rulegate cannot read; "
                             "ask before running it")
        # A program named by its path (./tools/backup.sh), or a script given to a shell, that is not
        # there cannot run: what it would do is read as usual, but it can never count as done.
        program_file = os.path.normpath(os.path.join(cwd, os.path.expanduser(tokens[0])))
        self.missing = (("/" in tokens[0] or via_shell) and not os.path.lexists(program_file)
                        and program_file not in self.written)
        if os.path.basename(tokens[0]) == "mkdir":
            self.made_parents(tokens, cwd)
        if os.path.basename(tokens[0]) == "touch":
            tokens = self.touch_creates(tokens, cwd)
            if tokens is None:
                return None
        if os.path.basename(tokens[0]) in COMPRESSORS and self.compresses(tokens, cwd):
            return None
        try:
            self.command(tokens, cwd)
        finally:
            self.missing = False
        if self.over_pending:
            # The command's own actions (a rebase) carry the change over the repository; one with none
            # (git pull, git checkout BRANCH) gets a write of the repository for it.
            own = [a for a in self.actions[start:] if a.kind and not a.unknown and a.part == self.part]
            if own:
                for action in own:
                    action.over = True
            else:
                self.changes_over(*self.over_pending)
            self.over_pending = None
        return None

    def download(self, text, cwd):
        """Add the kind the vocabulary gives curl's download, at the working folder."""
        for kind, _, _ in self.match(["curl", "https://example.org"]):
            self.add(kind["id"], ".", cwd, text)

    def copied_reads(self, read, paths, cwd, text, excludes):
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

    def copied_over(self, program, sources, tokens, cwd):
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

    def moves_own_files(self, tokens, cwd):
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

    def compresses(self, tokens, cwd):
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

    def touch_creates(self, tokens, cwd):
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

    def made_parents(self, tokens, cwd):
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

    def python_module(self, tokens, cwd, depth):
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

    def package_settings(self, tokens, cwd):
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

    def test_files(self, tokens, cwd, depth):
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

    def lifecycle(self, tokens, cwd, depth):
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

    def leaves_machine(self, tokens, cwd):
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

    def runs_migration_files(self, tokens, cwd, stdin_file):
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

    def leaving_kind(self):
        """The kind the vocabulary gives files leaving the machine: data.export, else publish; None if neither."""
        ids = {kind["id"] for kind in self.kinds}
        return next((c for c in ("data.export", "publish") if c in ids), None)

    def sent_by_pipe(self, tokens, cwd, stdin_file):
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

    def stage_sources(self, stage, cwd):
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

    def export_files(self, kind, sources, cwd, text, destinations):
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

    def serves_files(self, tokens, cwd):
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

    def copies_away(self, program, args, words):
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

    def compiled_code(self, program, words, tokens, cwd, written, unreadable, run_lines):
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

    def later(self, text, cwd, depth):
        """Read a command line that runs later or on its own (trap, at, a shell's start-up file): what
        it does counts, but this command working says nothing about it."""
        first = len(self.actions)
        self.shell(text, cwd, depth + 1)
        self.unsure.update(range(first, len(self.actions)))

    def deferred(self, program, tokens, cwd, depth, body, here, stdin_file, producer):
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

    def startup_file(self, prefix, cwd, depth):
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

    def from_stdin(self, path, tokens, language, stdin, stdin_file, args, producer, cwd, depth):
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

    def awk(self, tokens, cwd, depth):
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

    def parallel(self, tokens, producer, cwd, depth):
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

    # --- script files -------------------------------------------------------

    # Options that name a file the program writes its report or result to, for any program.
    OUTPUT_OPTIONS = ("--junitxml", "--junit-xml", "--output", "--output-file", "--outfile", "--out-file", "--html",
                      "--report-file", "--log-file", "--result-log", "--outDir", "--outFile", "--declarationDir")
    # Programs whose -o names the file they write (pytest's -o sets an option, so it is not here).
    DASH_O_WRITERS = {"gcc", "cc", "clang", "g++", "c++", "clang++", "rustc", "go", "pandoc", "nvcc", "ld", "as"}

    def tsc_outputs(self, tokens, cwd):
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

    def output_files(self, tokens, cwd):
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

    def note_writes(self, tokens, redirects, cwd, body):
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

    def runs_with_inputs(self, inner, files, replace, cwd, depth):
        """A shell or interpreter that xargs or find -exec runs is read once for each file it is given,
        with the file where it goes: in place of the replace string ({}), or after the command. When the
        files are not known, an unknown word takes their place, so a delete of it asks. Returns False
        for any other program."""
        inner = strip_wrappers(inner)
        if not inner:
            return False
        rewriter = SAME_AS.get(os.path.basename(inner[0]), os.path.basename(inner[0])) in FILE_REWRITERS
        if os.path.basename(inner[0]) not in SHELLS and scripts.program_name(inner[0]) not in INTERPRETERS:
            # A program that writes over the files it is given (sed -i, truncate, tee, cp) is read once per
            # file, as it is when the file is named, so a rewrite of kept data is its delete there too.
            if not rewriter or files is None or len(files) > 200:
                return False
        words = files if files is not None and len(files) <= 200 else [UNKNOWN_INPUT]
        for word in words or [UNKNOWN_INPUT]:
            if replace and any(replace in t for t in inner):
                self.simple([t.replace(replace, word) for t in inner], cwd, None, depth + 1)
            else:
                self.simple(inner + [word], cwd, None, depth + 1)
        return True

    def runs_stdin(self, tokens, language, text, path, args, cwd, depth, live=False):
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

    def key_tool_files(self, tokens, cwd):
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

    def appends_dependency(self, path, cwd, text):
        """Adding a line to a list of dependencies (`echo requests >> requirements.txt`, `tee -a
        requirements.txt`) adds a dependency, as `pip install requests` does."""
        if any(kind["id"] == "dependency.add" for kind in self.kinds):
            self.add("dependency.add", ".", cwd, text)

    def env_file_reads(self, tokens, cwd):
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

    def dotenv_command(self, tokens, cwd):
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

    def stdin_code_reads(self, language, code, args, tokens, cwd):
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

    def with_arguments(self, tokens, run):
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

    def script(self, tokens, cwd, depth, via_shell):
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

    def read_text(self, path, cwd):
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

    def read_code(self, language, text, args, tokens, where, cwd, depth, script=None, bases=None, level=0):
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

    def shaped_write(self, form, cwd, text):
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

    def code_extras(self, effects, where, tokens, cwd):
        """What code does besides its deletes, runs and writes: a function it picks by a name worked out when it
        runs (asked about where a rule keeps files here), and SQL it runs on a database of kept data."""
        text = " ".join(tokens)
        if effects.dynamic and self.protected_here():
            self.add_unknown(text, f"{where}: {effects.dynamic}, so Rulegate cannot tell what it deletes or runs, "
                             "and a rule keeps files in this repository from being changed; ask before running it")
        self.sql_databases(effects.databases or [], cwd, text, where)

    def database_client(self, tokens, cwd, body, here, stdin_file, producer):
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

    def database_data_deleted(self, text, what, how):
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

    def data_kinds_kept(self):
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

    def sql_databases(self, databases, cwd, text, where="the command"):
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

    def kept_data_written(self, line, cwd, text):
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

    def kept_data_deleted(self, path, cwd, text):
        target, full = relative(path, cwd, self.root)
        if not full or not os.path.lexists(full):
            return
        for kind, _, _ in self.match(["rm", path]):
            if self.delete_forbidden(kind["id"], target):
                self.add(kind["id"], path, cwd, text)

    IMPORT_LEVELS = 3  # modules importing modules, read this deep
    IMPORT_FILES = 50  # local modules read for one call at most

    def follow_imports(self, language, imports, script, bases, args, tokens, cwd, depth, level):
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

    def module_files(self, language, item, script, bases):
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

    def dotenv_reads(self, language, code, tokens, cwd):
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

    def protected_here(self):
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

    def command(self, tokens, cwd, files=None, unknown=""):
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

    def unlisted(self, tokens, cwd):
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

    def existing_paths(self, words, cwd):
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

    def reads_named_files(self, tokens, cwd, unknown=""):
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

    def command_as(self, kind, used, pattern, tokens, cwd, files, unknown):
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

    def files_inside(self, kind, folder, names, cwd, text, tokens=None):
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

    def link_names(self, tokens, cwd):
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

    def kept_by_rename(self, source, dest, cwd):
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

    def names_nothing(self, kind, arg, path, cwd, force=False):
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

    def is_folder(self, arg, cwd):
        if any(ch in arg for ch in "$`*?["):
            return False
        _, full = relative(arg, cwd, self.root)
        return bool(full) and os.path.isdir(full)

    def variable_words(self, arg, cwd):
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

    def listing(self, stages, cwd):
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

    def listing_substitutions(self, command, cwd):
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

    def find_files(self, tokens, cwd):
        files = find_files(tokens, cwd, self)
        if files is None:
            self.add_unknown(self.shown(" ".join(tokens)), "find would look at too many files to check one by one; "
                             "ask before running it")
        return files

    def spend(self, entries=1):
        """Count entries looked at on disk; False once the call has looked at too many."""
        self.work -= entries
        return self.work >= 0

    def find(self, tokens, cwd, depth=0):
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

    def fd(self, tokens, cwd, depth=0):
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

    def listed_program(self, tokens):
        """True when a vocabulary pattern names these leading words but its flags or operands leave this
        use out (pip install -e ., open .): a command the vocabulary knows, not an unknown program."""
        return any(argv_matches(tokens, pattern["argv"]) for kind in self.kinds for pattern in kind["commands"])

    def match(self, tokens):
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

    # --- task runners: make, npm run, just, task --------------------------------

    def runner(self, tokens, cwd, depth):
        """A task runner is read by the commands its target runs. Returns False for any other program."""
        program = os.path.basename(tokens[0])
        if program in MAKES:
            self.make(tokens, cwd, depth)
        elif program in PACKAGE_RUNNERS:
            if not self.package_script(tokens, cwd, depth):
                return False
        elif program == "just":
            self.just(tokens, cwd, depth)
        elif program in ("task", "go-task"):
            # A Taskfile is YAML, which is not read here: a task whose name says it deletes is asked about.
            words = [t for t in tokens[1:] if not t.startswith("-") and "=" not in t]
            self.target_says(tokens, words, "Rulegate does not read a Taskfile")
            self.vocabulary(tokens, cwd)
        else:
            return False
        return True

    def vocabulary(self, tokens, cwd):
        """What the vocabulary itself says the command does (make test, npm test), if it lists it."""
        listed, listed_cwd = take_global_options(tokens, cwd)
        if self.match(listed):
            self.command(listed, listed_cwd)

    def target_says(self, tokens, names, why):
        """Ask about a target that cannot be read when its name says it does what a rule restricts
        (clean, distclean, wipe-data), as named_after_kind does for a program it does not know."""
        hits = self.words_say(names)
        if hits:
            self.add_unknown(" ".join(tokens), f"{why}, and the target's name says {' or '.join(hits)}; "
                             "ask before running it")

    def words_say(self, names):
        said = [w for name in names for w in re.split(r"[-_.=:/]+", name.lower()) if w]
        roots = {search.stem(word) for word, _ in search.widened(" ".join(said))}
        for word in said:
            # A name made of a verb and more (distclean, cleanall) says the verb too.
            for verb in SAID_INSIDE:
                if verb in word and verb != word:
                    roots |= {search.stem(w) for w, _ in search.widened(verb)}
        return sorted(kind for kind, verbs in self.verbs.items() if roots & verbs)

    def run_plan(self, tokens, plan, cwd, depth, what):
        for command in plan.parse:
            self.shell(command, cwd, depth + 1)
        if plan.script:
            self.shell(plan.script, cwd, depth + 1)
        if plan.unclear:
            self.add_unknown(" ".join(tokens), f"{what}: {plan.unclear}, so Rulegate cannot tell all it deletes or "
                             "runs; ask before running it")

    def make(self, tokens, cwd, depth):
        """`make [options] [VAR=value] [targets]`: the recipes of the targets and their prerequisites."""
        files, goals, overrides, dry, keep_going, rest = [], [], {}, False, False, list(tokens[1:])
        runs = True
        while rest:
            word = rest.pop(0)
            if word == "--":
                goals += [w for w in rest if "=" not in w]
                overrides.update(w.split("=", 1) for w in rest if "=" in w)
                break
            if word.startswith("--"):
                name, eq, value = word.partition("=")
                if name in MAKE_LONG_VALUES and not eq:
                    value = rest.pop(0) if rest else ""
                if name in ("--file", "--makefile"):
                    files.append(value)
                elif name == "--directory":
                    cwd = os.path.normpath(os.path.join(cwd, os.path.expanduser(value)))
                elif name == "--eval":
                    self.add_unknown(" ".join(tokens), "make --eval adds to the Makefile while it runs; ask before running it")
                elif name in ("--just-print", "--dry-run", "--recon"):
                    dry = True
                elif name in ("--question", "--touch", "--version", "--help", "--print-data-base" if False else ""):
                    runs = runs and name not in ("--question", "--touch", "--version", "--help")
                elif name in ("--keep-going", "--ignore-errors"):
                    keep_going = True
                continue
            if word.startswith("-") and len(word) > 1:
                at = 1
                while at < len(word):
                    letter = word[at]
                    if letter in MAKE_SHORT_VALUES:
                        value = word[at + 1:] or (rest.pop(0) if rest else "")
                        if letter == "f":
                            files.append(value)
                        elif letter == "C":
                            cwd = os.path.normpath(os.path.join(cwd, os.path.expanduser(value)))
                        elif letter == "E":
                            self.add_unknown(" ".join(tokens), "make -E adds to the Makefile while it runs; "
                                             "ask before running it")
                        break
                    if letter in "jlO":
                        if letter != "O" and at + 1 == len(word) and rest and rest[0].isdigit():
                            rest.pop(0)
                        break
                    dry |= letter == "n"
                    keep_going |= letter in "ki"
                    runs = runs and letter not in "qtvh"
                    at += 1
                continue
            if "=" in word and not word.startswith("="):
                name, value = word.split("=", 1)
                overrides[name.rstrip(":+?")] = value
            else:
                goals.append(word)
        if not runs:
            return
        names = files or [n for n in ("GNUmakefile", "makefile", "Makefile") if self.file_here(n, cwd)][:1]
        texts = []
        for name in names:
            if name in ("-", "/dev/stdin"):
                self.add_unknown(" ".join(tokens), "make reads its Makefile from standard input; ask before running it")
                return
            full = os.path.normpath(os.path.join(cwd, os.path.expanduser(name)))
            if full in self.written and self.written[full] is None:
                self.add_unknown(" ".join(tokens), f"{name} is written by an earlier command in this same call, so "
                                 "what make runs cannot be read before it runs; ask before running it")
                return
            text = self.read_text(name, cwd) if self.file_here(name, cwd) else None
            if text is None and self.file_here(name, cwd):
                self.add_unknown(" ".join(tokens), f"{name} is not a text file Rulegate can read; ask before running it")
                return
            if text is not None:
                texts.append(text)
        if not texts:
            # No Makefile: make stops with an error. A target whose name says it deletes is asked about.
            self.target_says(tokens, goals, "there is no Makefile here for Rulegate to read")
            self.vocabulary(tokens, cwd)
            return
        plan = scripts.make_plan("\n".join(texts), goals, lambda path: self.read_text(path, cwd) if
                                 self.file_here(path, cwd) else None, lambda path: self.file_here(path, cwd),
                                 overrides, cwd, dry, keep_going)
        self.run_plan(tokens, plan, cwd, depth, "make")
        self.vocabulary(tokens, cwd)

    def file_here(self, name, cwd):
        full = os.path.normpath(os.path.join(cwd, os.path.expanduser(name)))
        return full in self.written or os.path.isfile(full)

    def package_script(self, tokens, cwd, depth):
        """`npm run NAME`, `yarn NAME`, `pnpm NAME`, `bun run NAME`: the script package.json gives NAME, with
        its pre and post scripts. Returns False when the words name no script (yarn add, pnpm install)."""
        program = os.path.basename(tokens[0])
        listed, cwd = take_global_options(tokens, cwd)
        words = [t for t in listed[1:]]
        while words and words[0].startswith("-") and words[0] not in ("--",):
            option = words.pop(0)
            if option in ("--workspace", "-w", "--workspaces", "-ws", "--filter", "-F", "--cwd", "--dir", "-C") or \
                    option.startswith(("--workspace=", "--filter=", "--cwd=", "--dir=")):
                return self.unread_script(tokens, words, f"{program} runs a script of another package", cwd)
        if not words:
            return False
        sub = words.pop(0)
        if sub in ("run", "run-script", "rum", "urn"):
            if not words:
                return True  # lists the scripts
            name = words.pop(0)
        elif sub in NPM_SCRIPT_WORDS and program in ("npm", "pnpm", "yarn"):
            name = NPM_SCRIPT_WORDS[sub]
        elif program in ("yarn", "pnpm") and sub not in RUNNER_OWN_WORDS.get(program, ()):
            name = sub
        else:
            return False
        args = words[1:] if words[:1] == ["--"] else words
        folder = cwd
        while True:
            if self.file_here(os.path.join(folder, "package.json"), cwd):
                break
            parent = os.path.dirname(folder)
            if parent == folder:
                folder = None
                break
            folder = parent
        if folder is None:
            if program == "bun" and sub == "run":
                return False  # bun run file.ts
            return self.unread_script(tokens, [name], "there is no package.json here for Rulegate to read", cwd)
        text = self.read_text(os.path.join(folder, "package.json"), cwd)
        if text is None:
            self.add_unknown(" ".join(tokens), "package.json is written by an earlier command in this same call, so "
                             "its scripts cannot be read before they run; ask before running it")
            return True
        plan = scripts.package_plan(text, name, args, around=program != "bun" or True)
        if plan is None and program in ("yarn", "pnpm", "bun") and \
                (installed_node_program(name, folder) or name in NODE_TOOLS or self.match([name, *args])):
            # No script of that name: yarn, pnpm and bun run the package's program of that name (`yarn prettier
            # --write src` is `prettier --write src`), from node_modules/.bin.
            self.shell(shlex.join([name, *args]), cwd, depth + 1)
            return True
        if plan is None:
            if program in ("yarn", "pnpm", "bun") and sub not in ("run", "run-script"):
                return False  # not a script: the runner's own command
            self.vocabulary(tokens, cwd)
            return True  # no such script: the runner stops with an error
        self.run_plan(tokens, plan, folder, depth, f"{program} run {name}")
        self.vocabulary(tokens, cwd)
        return True

    def unread_script(self, tokens, names, why, cwd):
        self.target_says(tokens, names, why)
        self.vocabulary(tokens, cwd)
        return True

    def just(self, tokens, cwd, depth):
        """`just [options] [VAR=value] [recipe [args]] ...`: the recipes, their dependencies and arguments."""
        rest, words, overrides, file, dry, runs = list(tokens[1:]), [], {}, None, False, True
        while rest:
            word = rest.pop(0)
            if word.startswith("-") and not words:
                name, eq, value = word.partition("=")
                if name in ("-f", "--justfile"):
                    file = value if eq else (rest.pop(0) if rest else "")
                elif name in ("-d", "--working-directory"):
                    value = value if eq else (rest.pop(0) if rest else "")
                    cwd = os.path.normpath(os.path.join(cwd, os.path.expanduser(value)))
                elif name == "--set" and len(rest) >= 2:
                    key = rest.pop(0)
                    overrides[key] = rest.pop(0)
                elif name in ("-n", "--dry-run"):
                    dry = True
                elif name in ("-c", "--command"):
                    command = value if eq else (rest.pop(0) if rest else "")
                    self.shell(" ".join([command] + rest), cwd, depth + 1)
                    return
                elif name in JUST_NO_RUN:
                    runs = False
                elif name in JUST_VALUES and not eq and rest:
                    rest.pop(0)
                continue
            if "=" in word and not words:
                key, value = word.split("=", 1)
                overrides[key] = value
            else:
                words.append(word)
        if not runs:
            return
        folder, path = cwd, None
        if file:
            path = os.path.normpath(os.path.join(cwd, os.path.expanduser(file)))
            folder = os.path.dirname(path)
        else:
            while path is None:
                try:
                    found = [n for n in os.listdir(folder) if n.lower() in ("justfile", ".justfile")]
                except OSError:
                    found = []
                found += [os.path.basename(f) for f in self.written if os.path.dirname(f) == folder
                          and os.path.basename(f).lower() in ("justfile", ".justfile")]
                if found:
                    path = os.path.join(folder, sorted(found)[0])
                elif os.path.dirname(folder) == folder:
                    break
                else:
                    folder = os.path.dirname(folder)
        if path is None or not self.file_here(path, cwd):
            self.target_says(tokens, words, "there is no justfile here for Rulegate to read")
            return
        text = self.read_text(path, cwd)
        if text is None:
            self.add_unknown(" ".join(tokens), "the justfile cannot be read before it runs; ask before running it")
            return
        self.run_plan(tokens, scripts.just_plan(text, words, overrides, dry), folder, depth, "just")

    # --- containers: docker and podman run a command with folders of this machine mounted -------------

    def container(self, tokens, cwd, depth):
        """`docker run -v HOST:CONTAINER IMAGE CMD`: CMD read with the container's paths mapped back to this
        machine's files. Where they cannot be mapped (docker exec, compose, a mount Rulegate cannot place),
        a command that deletes or changes files is asked about. Returns False for any other program."""
        program = os.path.basename(tokens[0])
        if program not in CONTAINER_PROGRAMS and program not in COMPOSE_PROGRAMS:
            return False
        rest, remote = list(tokens[1:]), False
        while rest and rest[0].startswith("-"):
            option = rest.pop(0)
            name, eq, _ = option.partition("=")
            remote |= name in CONTAINER_REMOTE
            if name in CONTAINER_GLOBAL_VALUES and not eq and rest:
                rest.pop(0)
        compose = program in COMPOSE_PROGRAMS
        if rest[:1] == ["compose"]:
            compose = True
            rest.pop(0)
            while rest and rest[0].startswith("-"):
                name, eq, _ = rest.pop(0).partition("=")
                if name in COMPOSE_GLOBAL_VALUES and not eq and rest:
                    rest.pop(0)
        if rest[:1] == ["container"] and not compose:
            rest.pop(0)
        if self.docker_volumes(program, compose, rest, cwd, " ".join(tokens)):
            return True
        if not rest or rest[0] not in ("run", "exec"):
            return False
        sub = rest.pop(0)
        mounts, workdir, entrypoint, unmapped = [], None, None, ""
        values = (COMPOSE_RUN_VALUES if sub == "run" else COMPOSE_EXEC_VALUES) if compose else \
            (CONTAINER_RUN_VALUES if sub == "run" else CONTAINER_EXEC_VALUES)
        flags = (COMPOSE_FLAGS if compose else CONTAINER_RUN_FLAGS if sub == "run" else CONTAINER_EXEC_FLAGS)
        given = []  # (option, value)
        while rest and rest[0].startswith("-") and rest[0] != "-":
            option = rest.pop(0)
            if option == "--":
                break
            if option.startswith("--"):
                name, eq, value = option.partition("=")
                if eq:
                    given.append((name, value))
                elif name in values:
                    given.append((name, rest.pop(0) if rest else ""))
                elif name not in flags:
                    self.add_unknown(" ".join(tokens), f"{program} {sub} has an option Rulegate does not know ({name}), "
                                     "so where its command starts cannot be read; ask before running it")
                    return True
                continue
            at = 1
            while at < len(option):
                letter = "-" + option[at]
                if letter in values:
                    value = option[at + 1:].lstrip("=") or (rest.pop(0) if rest else "")
                    given.append((letter, value))
                    break
                if letter not in flags:
                    self.add_unknown(" ".join(tokens), f"{program} {sub} has an option Rulegate does not know ({letter}), "
                                     "so where its command starts cannot be read; ask before running it")
                    return True
                at += 1
        for name, value in given:
            if name in ("-v", "--volume"):
                mount = self.bind_mount(value.split(":"), cwd)
                if mount == "unknown":
                    unmapped = unmapped or f"the mount {value} cannot be placed on this machine"
                elif mount:
                    mounts.append(mount)
            elif name == "--mount":
                fields = dict((f.split("=", 1) + [""])[:2] for f in value.split(","))
                if fields.get("type", "volume") != "bind":
                    continue
                if any(k in fields and fields[k] in ("", "true", "1") for k in ("readonly", "ro")):
                    continue
                source = fields.get("source", fields.get("src", ""))
                target = fields.get("target", fields.get("destination", fields.get("dst", "")))
                mount = self.bind_mount([source if source.startswith(("/", ".", "~")) else "./" + source, target], cwd)
                if mount == "unknown":
                    unmapped = unmapped or f"the mount {value} cannot be placed on this machine"
                elif mount:
                    mounts.append(mount)
            elif name in ("-w", "--workdir"):
                workdir = value
            elif name == "--entrypoint":
                entrypoint = value
            elif name == "--volumes-from":
                unmapped = unmapped or f"it mounts the folders of container {value}, which are not on the command line"
        if compose:
            unmapped = unmapped or "the service's mounts are in the compose file, which Rulegate does not read"
        elif sub == "exec":
            unmapped = unmapped or "the container's mounts were set when it started, not on this command line"
        if remote:
            unmapped = unmapped or "it runs on another machine's container engine"
        if not rest:
            if unmapped:
                self.add_unknown(" ".join(tokens), f"{unmapped}, and what the container runs cannot be read; "
                                 "ask before running it")
            return True
        rest.pop(0)  # the image, service or container
        command = ([entrypoint] if entrypoint else []) + rest
        if not command:
            if mounts or unmapped:
                where = ", ".join(host for _, host in mounts) or "files it may reach"
                self.add_unknown(" ".join(tokens), f"the image's own command runs with {where} mounted, and what it "
                                 "does cannot be read from the command line; ask before running it")
            return True
        if unmapped:
            mounts = []
        if not mounts and not unmapped:
            return True  # nothing of this machine is in the container: what it deletes is its own
        inner_cwd = CONTAINER_UNKNOWN
        if workdir is not None and not unmapped:
            inner_cwd = self.in_container(os.path.normpath(os.path.join("/", workdir)), mounts)
        text = ABSOLUTE_IN_TEXT.sub(lambda m: self.in_container(os.path.normpath(m.group(0)) if m.group(0) != "/" else "/",
                                                                mounts, unmapped), shlex.join(command))
        why = unmapped or ("the image picks the folder the command runs in, so a path relative to it cannot be "
                           "mapped to this machine's files")
        start = len(self.actions)
        self.shell(text, inner_cwd, depth + 1)
        self.place_container_actions(start, " ".join(tokens), why)
        return True

    def docker_volumes(self, program, compose, rest, cwd, text):
        """Commands that delete container volumes (docker volume rm v, docker volume prune, docker compose
        down -v, docker system prune --volumes, docker rm -v). What a volume holds is not on this machine's
        files where Rulegate can look, so the delete is of an unknown place: never allowed in silence.
        Returns True for such a command."""
        words = [w for w in rest if not w.startswith("-")]
        flags = [w for w in rest if w.startswith("-")]
        volumes_flag = any(f in ("-v", "--volumes") or (f.startswith("-") and not f.startswith("--") and "v" in f)
                           for f in flags)
        names = None
        if compose and words[:1] in (["down"], ["rm"]) and volumes_flag:
            names = []
        elif not compose and words[:1] == ["volume"] and words[1:2] in (["rm"], ["remove"], ["prune"]):
            names = words[2:] if words[1] != "prune" else []
        elif not compose and words[:2] == ["system", "prune"] and "--volumes" in flags:
            names = []
        elif not compose and words[:1] in (["rm"], ["remove"]) and volumes_flag:
            names = []
        if names is None:
            return False
        kinds = [kind["id"] for kind, _, _ in self.match(["rm", "x"])]
        why = (f"{program} deletes container volumes, whose files Rulegate cannot see; ask before running it")
        for kind in kinds:
            for name in names or [""]:
                place = DOCKER_VOLUMES + ("/" + name if name and "/" not in name else "")
                self.add(kind, place, cwd, text, unknown=why, subtree=True)
        if not kinds:
            self.add_unknown(text, why)
        return True

    def bind_mount(self, parts, cwd):
        """(container path, full path here) of a writable bind mount; None for a named or read-only volume,
        "unknown" when the folder here is only known when the command runs."""
        if any(ch in part for part in parts for ch in "$`"):
            return "unknown"
        if len(parts) < 2 or not parts[1]:
            return None
        source, target, options = parts[0], parts[1], (parts[2] if len(parts) > 2 else "")
        if not source.startswith(("/", ".", "~")) and "$" not in source:
            return None  # a named volume
        if "ro" in options.split(",") or "readonly" in options.split(","):
            return None
        if "$" in source or "`" in source:
            return "unknown"
        full = os.path.normpath(os.path.join(cwd, os.path.expanduser(source)))
        if shlex.quote(full) != full:
            return "unknown"
        return os.path.normpath(os.path.join("/", target)), full

    def in_container(self, path, mounts, unmapped=""):
        """The path here for a path in the container: under a mount, the folder it is mounted from;
        anywhere else the container's own (CONTAINER_ONLY), or unknown when the mounts cannot be read."""
        if unmapped:
            return CONTAINER_UNKNOWN + path
        for target, host in sorted(mounts, key=lambda m: -len(m[0])):
            if path == target or path.startswith(target.rstrip("/") + "/"):
                return os.path.normpath(host + "/" + path[len(target):])
        return CONTAINER_ONLY + path

    def place_container_actions(self, start, text, why):
        """Settle the actions read from a container's command: one on the container's own files is
        dropped; one whose place here is not known is asked about, unless it only reads."""
        read = self.kind_for_tool("Read")
        keep, moved = [], {}
        for at in range(start, len(self.actions)):
            action = self.actions[at]
            if action.target.startswith(CONTAINER_ONLY + "/") or action.target == CONTAINER_ONLY:
                continue
            if action.kind and (action.target.startswith(CONTAINER_UNKNOWN + "/") or action.target == CONTAINER_UNKNOWN):
                if action.kind == read:
                    continue
                action = Action("", "", True, [], [], False, f"{why}; ask before running it",
                                self.shown(text), after=action.after, part=action.part)
            moved[at] = start + len(keep)
            keep.append(action)
        for action in keep:
            action.after = [moved.get(i, i) for i in action.after if i < start or i in moved]
        self.actions[start:] = keep
        self.unsure = {i for i in self.unsure if i < start} | {moved[i] for i in self.unsure if i in moved}

    # --- git commands that throw away uncommitted work ----------------------------

    def git_discards(self, tokens, cwd):
        """Read what a git command throws away, as the delete of each file it loses changes to. Returns
        True when the command changes nothing at all (git clean -n), so nothing else is read for it.

        `git checkout -- PATH`, `git restore PATH`, `git reset --hard`, `git checkout -f`, `git switch
        --discard-changes` lose the uncommitted changes of the files they reset; `git stash drop` and
        `git stash clear` lose the changes kept in the stash. Which files those are is read from git.
        """
        words = [t for t in tokens[1:]]
        while words and words[0].startswith("-"):
            words.pop(0)
        if not words:
            return False
        sub, args = words[0], words[1:]
        short = "".join(a[1:] for a in args if a.startswith("-") and not a.startswith("--"))
        if sub == "clean" and ("--dry-run" in args or "n" in short):
            return True  # lists what it would delete and deletes nothing
        if sub == "clean" and self.git_clean(args, cwd, " ".join(tokens)):
            return True
        delete_kinds = {kind["id"] for kind, _, _ in self.match(["rm", "x"])}
        if any(kind["id"] in delete_kinds for kind, _, _ in self.match(tokens)):
            return False  # the vocabulary already reads it as a delete
        before, dash, after = (args[:args.index("--")], True, args[args.index("--") + 1:]) if "--" in args \
            else (args, False, [])
        named = [a for a in before if not a.startswith("-")]
        whole, tree, paths, stash = False, None, None, None
        if sub == "checkout":
            if any(a in ("-b", "-B", "--orphan", "--detach") for a in before):
                return False
            force = "--force" in before or "f" in short
            if dash:
                tree, paths = (named[0] if named else None), after
            elif named and self.is_commit(named[0], cwd):
                tree, paths = named[0], named[1:]
            else:
                paths = named
            if not paths:
                paths, whole = None, force or "--patch" in before or "p" in short
        elif sub == "restore":
            staged = "--staged" in before or "S" in short
            worktree = "--worktree" in before or "W" in short
            if staged and not worktree:
                return False  # only the staged copy is reset; the file keeps its changes
            source = next((a.split("=", 1)[1] for a in before if a.startswith("--source=")), None)
            source = source or next((before[i + 1] for i, a in enumerate(before[:-1]) if a in ("--source", "-s")), None)
            paths = [a for i, a in enumerate(before) if not a.startswith("-") and (i == 0 or before[i - 1] not in ("--source", "-s"))]
            paths += after
            tree = source or ("HEAD" if staged else None)
            if not paths:
                return False  # git restore with no path stops with an error
        elif sub == "reset":
            whole = "--hard" in before
        elif sub == "checkout-index":
            # It writes the staged copy over each file it names (all with -a): with -f over files that exist,
            # so a file's changes that are not staged are lost.
            if not ("--force" in before or "f" in short) or any(a.startswith("--prefix") for a in before):
                return False  # without -f it leaves files that exist alone; --prefix writes elsewhere
            whole = "--all" in before or "a" in short
            paths = None if whole else (named + after) or None
            tree = "index"
        elif sub == "switch":
            whole = any(a in ("--discard-changes", "--force", "-f") for a in before)
        pushing = False
        if sub == "stash":
            step = args[0] if args and not args[0].startswith("-") else "push"
            if step in ("drop", "clear"):
                stash = step
            elif step in ("push", "save"):
                pushing = True
            elif step in ("pop", "apply"):
                self.stashed = self.stashed[:-1]  # the changes are back in the files
        if not (whole or paths or stash or pushing):
            return False
        text = " ".join(tokens)
        top = self.git(cwd, "rev-parse", "--show-cdup")
        if top is None:
            # git cannot be run here; read the paths as deleted, and anything else as unknown.
            if paths:
                for path in paths:
                    for kind, _, _ in self.match(["rm", "-r", path]):
                        self.add(kind["id"], path, cwd, text)
            else:
                self.add_unknown(text, "git could not be run to see which uncommitted changes this throws away; "
                                 "ask before running it")
            return False
        if top is False:
            return False  # not in a git repository: the command stops with an error
        top = os.path.normpath(os.path.join(cwd, top.strip()))  # as the repository is named here, links kept
        if pushing:
            # `git stash` keeps the changes in the stash and resets the files; a later `git stash drop` or
            # `git stash clear` in the same call loses them, though the stash is empty when the call is checked.
            given = args[1:] if args[:1] == ["push"] else [] if args[:1] == ["save"] else args
            spec = ["--"] + (given[given.index("--") + 1:] if "--" in given else
                             [a for i, a in enumerate(given) if not a.startswith("-")
                              and not (i and given[i - 1] in ("-m", "--message", "--pathspec-from-file"))])
            kept = set((self.git(cwd, "diff", "--name-only", "-z", "--no-relative", "--diff-filter=d", "HEAD", *spec)
                        or "").split("\0"))
            every = "--all" in args or "a" in short
            untracked = every or "--include-untracked" in args or "u" in short
            if untracked:
                kept |= set((self.git(top, "ls-files", "--others", "--exclude-standard", "-z", *spec) or "").split("\0"))
                # Rulegate's own store is a folder git does not track: --all sweeps it into the stash, and
                # --include-untracked does too when it is not ignored. The checks would stop with it gone.
                store = os.path.join(top, ".rulegate")
                if os.path.isdir(store) and (every or self.git(top, "check-ignore", "-q", ".rulegate") is False):
                    kind = self.kind_for_tool("Write")
                    if kind:
                        self.add(kind, store, cwd, text)
            entry = (top, sorted(p for p in kept if p))
            self.stashed.append(entry)
            for path in entry[1]:
                # The stash keeps the changes (git stash pop brings them back), so nothing is lost; but changes
                # someone else made to data no rule lets be deleted leave the files, so the owner is asked, unless
                # the same call puts them back (pop, apply) or drops them (a delete, read as one).
                target, _ = relative(path, top, self.root)
                kinds = [kind["id"] for kind, _, _ in self.match(["rm", path])]
                if any(self.delete_forbidden(k, target) for k in kinds) and not self.own_changes_only(path, top):
                    self.stash_asks.append((entry, text, f"git stash takes the uncommitted changes to {target} out "
                                            "of the files, and a rule keeps that data from being deleted; they come "
                                            "back with git stash pop, so ask the owner first"))
                    break
            return False
        if stash:
            refs = [args[1]] if stash == "drop" and len(args) > 1 else ["stash@{0}"]
            if stash == "clear":
                listed = self.git(cwd, "stash", "list", "--format=%gd")
                refs = (listed or "").split()
            lost, just_stashed = set(), set()
            for ref in refs:
                found = self.git(cwd, "stash", "show", "--name-only", "-z", "--include-untracked", ref)
                if found is None or found is False:
                    found = self.git(cwd, "stash", "show", "--name-only", "-z", ref)
                lost |= set((found or "").split("\0"))
            # Changes stashed earlier in this same call are lost too: the top one for a drop, all for a clear.
            if self.stashed and (stash == "clear" or refs in (["stash@{0}"], ["0"])):
                for where, files in (self.stashed if stash == "clear" else self.stashed[-1:]):
                    lost |= {os.path.relpath(os.path.join(where, f), top) for f in files}
                    just_stashed |= {os.path.relpath(os.path.join(where, f), top) for f in files}
                self.stashed = [] if stash == "clear" else self.stashed[:-1]
        else:
            spec = ["--"] + (paths or [])
            lost = set((self.git(cwd, "diff", "--name-only", "-z", "--no-relative", "--diff-filter=d", *spec) or "").split("\0"))
            if (tree is not None or whole) and tree != "index":
                lost |= set((self.git(cwd, "diff", "--name-only", "-z", "--no-relative", "--diff-filter=d", "HEAD", *spec)
                             or "").split("\0"))
            if tree is not None and tree not in ("HEAD", "@", "index") and paths:
                # Taking files from another commit or branch writes its copy over each file that differs
                # from it: what the file holds now is gone, even when it was committed.
                changed = self.git(cwd, "diff", "--name-only", "-z", "--no-relative", tree, *spec)
                write = self.kind_for_tool("Write")
                # Each file it writes another commit's copy over is edited, as an Edit of it is (a rule that keeps
                # a validated file from being changed meets it); when git cannot say, each file named may be.
                for path in ([os.path.join(top, p) for p in changed.split("\0") if p] if changed else
                             paths if changed is False or changed is None else []):
                    if write:
                        self.add(write, path, cwd, text)
                if changed is False:
                    for path in paths:
                        target, full = relative(path, cwd, self.root)
                        if full and self.resource_kinds(target, full if os.path.isdir(full) else None)[0]:
                            self.add_unknown(text, f"git cannot say what {tree} holds for {self.shown(path)}, so "
                                             "Rulegate cannot tell what it writes over; ask before running it")
                            break
                elif changed:
                    self.data_replaced([p for p in changed.split("\0") if p], top, text)
        own = tree in (None, "HEAD", "@", "index") and not stash
        lost_own = set()
        if stash == "drop" and just_stashed and refs in (["stash@{0}"], ["0"]):
            # `git stash && git stash drop`: what is dropped is what this call put in the stash, which is the
            # files' changes now. Where those are only the session's own, only the session's work is lost.
            lost = lost_own = just_stashed
        owners = False
        for path in sorted(p for p in lost if p):
            kinds = [kind["id"] for kind, _, _ in self.match(["rm", path])]
            target, _ = relative(path, top, self.root)
            if (own or path in lost_own) and not any(self.delete_forbidden(k, target) for k in kinds) and self.own_changes_only(path, top):
                # The file was clean when the session first changed it: only the session's own work is undone.
                # Data no rule lets be deleted is still checked, as someone else may have changed it since.
                continue
            if not scratch_path(target, self.resource_kinds(target, None)[1]):
                owners = True  # build output, caches and scratch are made again: losing them is no reset
            for kind in kinds:
                self.add(kind, path, top, text)
        if owners and sub == "reset" and whole:
            # `git reset --hard` (no commit, or HEAD) moves no branch, but it is a reset as a rule on resetting
            # means it when it throws away the owner's uncommitted work; the delete of each file's changes is
            # judged above. Discarding the work tree another way (checkout ., restore ., stash drop) is not.
            for kind, used, pattern in self.match(["git", "reset", "--hard"]):
                if pattern.get("argv") == ["git", "reset"]:
                    self.command_as(kind, used, pattern, ["git", "reset", "--hard"], cwd, None, "")
        return False

    def git_clean(self, args, cwd, text):
        """`git clean` deletes only files git does not track: git itself lists which (`git clean -n` with the
        same options and paths), and each one is the delete. Returns False when git cannot list them (the
        command is then read as a delete of the whole folder)."""
        if any(a in ("-i", "--interactive") or (a.startswith("-") and not a.startswith("--") and "i" in a[1:])
               for a in args):
            return False  # it asks which files on the terminal
        keep, at, dash = [], 0, False
        while at < len(args):
            word = args[at]
            if dash or not word.startswith("-"):
                keep.append(word)
            elif word == "--":
                dash = True
                keep.append(word)
            elif word in ("-e", "--exclude") and at + 1 < len(args):
                keep += [word, args[at + 1]]
                at += 1
            elif word.startswith("--exclude=") or word in ("-d", "-x", "-X", "--quiet", "-q"):
                keep.append(word)
            elif word.startswith("--"):
                if word not in ("--force",):
                    return False  # an option this reading does not know
            else:
                letters = word[1:]
                if set(letters) - set("fdxXqe"):
                    return False
                if "e" in letters:
                    if not letters.endswith("e") or at + 1 >= len(args):
                        return False
                    keep += [f"-{letters.replace('f', '').replace('q', '')}", args[at + 1]]
                    at += 1
                else:
                    keep += [f"-{c}" for c in letters if c in "dxX"]
                if letters.count("f") > 1:
                    keep.append("-ff")
            at += 1
        listed = self.git(cwd, "-c", "core.quotepath=off", "clean", "-n", *keep)
        if not isinstance(listed, str):
            return False
        for line in listed.splitlines():
            if not line.startswith("Would remove "):
                continue
            path = line[len("Would remove "):]
            if path.endswith("/") and holds_no_files(os.path.join(cwd, path)):
                continue  # an empty folder (or folders): nothing is lost
            words =["rm", "-r", path] if path.endswith("/") else ["rm", path]
            for kind, _, _ in self.match(words):
                self.add(kind["id"], path.rstrip("/") or ".", cwd, text)
        return True

    def git_extras(self, tokens, cwd, depth):
        """What a git command runs besides git itself, and what it changes that no kind lists.

        An alias that starts with ! is a shell command (`git config alias.x '!rm -rf src'; git x`,
        `git -c alias.x=... x`), and another alias is the git command it stands for. Hooks written in
        this call or earlier in the session run as scripts (in .git/hooks, or core.hooksPath). Settings
        that name a program (core.fsmonitor, core.pager ...) run it. `git push origin +main` forces the
        push, `git reset COMMIT` moves the branch, and `git pull`, `git checkout BRANCH`, `git stash pop`
        change files git chooses. Returns the tokens to read on, or None when nothing more is read.
        """
        settings, rest, at_cwd = dict(self.git_settings), list(tokens[1:]), cwd
        while rest and rest[0].startswith("-"):
            option = rest.pop(0)
            name, eq, value = option.partition("=")
            if name == "-c" and rest:
                key, _, val = rest.pop(0).partition("=")
                settings[key.lower()] = val
                if GIT_RUNS_SETTING.match(key.lower()):
                    self.git_setting_runs(key, val, cwd, depth)
            elif name == "-C":
                path = value if eq else (rest.pop(0) if rest else "")
                at_cwd = self.settle(os.path.normpath(os.path.join(at_cwd, os.path.expanduser(path))))
            elif name in ("--git-dir", "--work-tree", "--namespace") and not eq and rest:
                rest.pop(0)
        if not rest:
            return tokens
        sub, args = rest[0], rest[1:]
        text = " ".join(tokens)
        if sub == "config":
            self.git_config(args, at_cwd, depth)
            return tokens
        if sub not in ("help", "version"):
            # Settings this repository keeps that name a program git runs (set by an earlier call).
            kept = self.git(at_cwd, "config", "--local", "--get-regexp", GIT_RUNS_SETTING.pattern.replace("(?:", "("))
            for line in (kept or "").splitlines():
                key, _, value = line.partition(" ")
                if key.lower() not in settings and GIT_RUNS_SETTING.match(key.lower()):
                    self.git_setting_runs(key, value, at_cwd, depth)
        if sub not in GIT_BUILTINS and depth < 5:
            body = settings.get("alias." + sub.lower())
            if body is None:
                found = self.git(at_cwd, "config", "--get", "alias." + sub)
                body = found.strip() if found else None
            if body:
                if body.startswith("!"):
                    self.shell(body[1:] + (" " + shlex.join(args) if args else ""), at_cwd, depth + 1)
                else:
                    self.shell(shlex.join(tokens[:len(tokens) - len(rest)]) + " " + body
                               + (" " + shlex.join(args) if args else ""), cwd, depth + 1)
                return None
        if sub not in GIT_READS and sub not in ("help", "version", "--version"):
            self.git_hooks(settings, at_cwd, depth)
        before_dash = args[:args.index("--")] if "--" in args else args
        if sub == "push" and any(a in ("--dry-run", "-n") for a in before_dash):
            return None  # it only says what it would push
        if sub == "push":
            self.push_carries(at_cwd, text)
        if sub == "rebase" and any(a in ("--abort", "--quit", "--continue", "--skip", "--show-current-patch",
                                         "--edit-todo") for a in before_dash):
            # It ends or goes on with a rebase that was checked when it started; --abort puts the branch back.
            if not any(a in ("--quit", "--show-current-patch", "--edit-todo") for a in before_dash):
                self.changes_over(at_cwd, text)
            return None
        if sub == "replace" and any(not a.startswith("-") or a in ("-d", "--delete", "--edit", "-e", "--graft",
                                                                     "--convert-graft-file", "-f", "--force")
                                    for a in args) and not any(a in ("-l", "--list") for a in args):
            # A replace ref makes git show another commit in place of one: the history git shows is rewritten.
            for kind, _, _ in self.match(["git", "rebase"]):
                self.add(kind["id"], ".", at_cwd, text)
            return None
        if sub in ("show", "cat-file"):
            self.git_object_reads(args, at_cwd, text)
        if sub in ("log", "whatchanged", "show", "diff", "format-patch", "stash", "status", "add"):
            self.git_output_reads(sub, args, at_cwd, text)
        if sub == "bundle" and args[:1] == ["create"]:
            self.git_bundle(args[1:], at_cwd, text)
        if sub == "grep":
            self.git_grep(args, at_cwd, text, depth)
            return None
        if sub in ("add", "stage", "commit"):
            self.git_stages(sub, args, at_cwd, text)
        if sub == "pull" and not any(t in ("--rebase", "-r", "--no-rebase", "--ff-only") or t.startswith("--rebase=")
                                     for t in args):
            # pull.rebase (git -c pull.rebase=true pull, git config pull.rebase true, or the repository's own
            # setting) makes a plain pull rebase the local commits, as --rebase does.
            setting = settings.get("pull.rebase")
            if setting is None:
                found = self.git(at_cwd, "config", "--get", "pull.rebase")
                setting = found.strip() if found else None
            if setting is not None and setting.lower() not in ("false", "no", "off", "0", ""):
                tokens = tokens + ["--rebase"]
        if sub == "pull" and any(t.startswith("--rebase=") for t in tokens):
            # --rebase=false merges; --rebase=true, merges or interactive rebase the local commits, as --rebase does.
            off = any(t in ("--rebase=false", "--rebase=no") for t in tokens)
            tokens = [t for t in tokens if not t.startswith("--rebase=")] + ([] if off else ["--rebase"])
        if sub == "pull" and any(t in ("--rebase", "-r") for t in tokens) and self.nothing_to_rebase(args, at_cwd):
            # A rebase moves the branch's own commits onto what it pulls: with none, it rewrites nothing and is
            # the plain pull (a fast-forward) it then is.
            tokens = [t for t in tokens if t not in ("--rebase", "-r")]
        if sub == "push" and any(a.startswith("+") and len(a) > 1 for a in args if not a.startswith("-")):
            tokens = tokens + ["--force"]  # +REF in a refspec forces that ref
        if sub == "reset":
            before = args[:args.index("--")] if "--" in args else args
            words = [a for a in before if not a.startswith("-")]
            if (not any(a.startswith("-") and a != "-q" and a != "--quiet" for a in before) and "--" not in args
                    and len(words) == 1 and words[0] not in ("HEAD", "@")
                    and (self.is_commit(words[0], at_cwd) or names_revision(words[0], at_cwd))):
                tokens = tokens + ["--mixed"]  # git reset COMMIT moves the branch, as --mixed does
        self.git_changes(sub, args, at_cwd, text)
        if sub in ("commit", "merge", "cherry-pick", "am", "revert", "pull"):
            self.made_commits = True
        return tokens

    def git_stages(self, sub, args, cwd, text):
        """`git add` (., -A, -u, paths) and `git commit -a` or with paths put files into the index, to be
        committed. Staging changes no file in the work tree; it is read as a read of each file it would stage
        that a rule singles out by kind (a .env that is neither tracked nor ignored), so `git add -A` meets the
        rule on secrets as `git add .env` does, and staging ordinary files stays an ordinary command."""
        read = self.kind_for_tool("Read")
        if not read or not self.resources:
            return
        before = args[:args.index("--")] if "--" in args else args
        paths, flags, skip = [], set(), False
        for a in before:
            if skip:
                skip = False
            elif a.startswith("--"):
                flags.add(a.split("=", 1)[0])
                skip = a in GIT_STAGE_VALUES
            elif a.startswith("-") and len(a) > 1:
                for at, letter in enumerate(a[1:]):
                    flags.add("-" + letter)
                    if "-" + letter in GIT_STAGE_VALUES:
                        skip = at == len(a) - 2  # -mMSG holds its value; -am takes the next word
                        break
            else:
                paths.append(a)
        paths += args[args.index("--") + 1:] if "--" in args else []
        if "--pathspec-from-file" in flags or {"-p", "--patch", "-i", "--interactive", "-e", "--edit"} & flags \
                and sub != "commit":
            return  # the paths are in a file, or chosen by hand: it stages only what the owner picks
        if sub == "commit":
            if not ({"-a", "--all"} & flags or paths):
                return
            untracked, update = False, True
        else:
            if {"-n", "--dry-run"} & flags:
                return
            update = True
            untracked = not ({"-u", "--update"} & flags)
            if not paths and not ({"-A", "--all", "-u", "--update", "--no-ignore-removal"} & flags):
                return  # `git add` with no paths stages nothing
        spec = ["--", *paths] if paths else []
        found = []
        if untracked:
            others = ["--others"] if {"-f", "--force"} & flags and paths else ["--others", "--exclude-standard"]
            found += (self.git(cwd, "ls-files", "-z", *others, *spec) or "").split("\0")
        if update:
            found += (self.git(cwd, "ls-files", "-z", "--modified", *spec) or "").split("\0")
        for name in dict.fromkeys(f for f in found if f):
            target, full = relative(name, cwd, self.root)
            if matching(target, self.resources):
                self.add(read, name, cwd, text)

    def git_object_reads(self, args, cwd, text):
        """`git show REV:PATH` and `git cat-file -p REV:PATH` print a file as a commit holds it: a read of
        that file (a path after the colon is from the top of the repository, unless it starts with ./)."""
        read = self.kind_for_tool("Read")
        if not read:
            return
        top = self.git(cwd, "rev-parse", "--show-toplevel")
        top = top.strip() if top else cwd
        for arg in args:
            if arg.startswith("-") or ":" not in arg or arg.startswith(":/") or "://" in arg:
                continue
            path = arg.split(":", 1)[1]
            if not path:
                continue
            base = cwd if path.startswith(("./", "../")) else top
            self.add(read, os.path.normpath(os.path.join(base, path)), cwd, text)

    def git_output_reads(self, sub, args, cwd, text):
        """`git log -p`, `git show [REV]`, `git diff [REV] [-- PATH]`, `git format-patch --stdout`, `git stash show
        -p`, `git status -v` and `git add -p` print the changes they show, lines of each file included: a read of
        each such file a rule singles out (a .env, patient records). Which files they show is asked of git itself,
        with the same words and --name-only, which prints only the names. Forms that print no lines (--stat,
        --name-only, --name-status, --shortstat ...) read nothing. When git cannot list them, the call is asked about."""
        read = self.kind_for_tool("Read")
        if not read or not self.resources:
            return
        before = args[:args.index("--")] if "--" in args else list(args)
        paths = args[args.index("--") + 1:] if "--" in args else []
        names = {a.split("=", 1)[0] for a in before if a.startswith("--")}
        letters = {"-" + ch for a in before if a.startswith("-") and not a.startswith("--") and not a[1:].isdigit()
                   for ch in a[1:2]}
        flags = names | letters
        patch = bool(flags & GIT_PATCH_FLAGS) or any(re.fullmatch(r"-U\d*", a) for a in before)
        quiet = bool(flags & GIT_NO_PATCH_FLAGS)
        # The words that choose the commits and files, without those that choose what is printed: git is asked
        # for the names alone, with its own options first (git wants them before the revisions).
        kept = [a for a in before if not a.startswith(GIT_LISTING_DROPS) and a not in ("-z", "--graph", "--oneline")
                and a.split("=", 1)[0] not in GIT_PATCH_FLAGS | GIT_NO_PATCH_FLAGS and not re.fullmatch(r"-U\d*", a)]
        tail = ["--", *paths] if "--" in args else []
        lists = []
        if sub in ("log", "whatchanged"):
            if not patch:
                return
            lists.append(["log", "--name-only", "--format=", *kept, *tail])
        elif sub == "show":
            if quiet and not patch:
                return
            if any(":" in a and not a.startswith("-") for a in before):
                return  # REV:PATH prints the file itself (git_object_reads)
            lists.append(["show", "--name-only", "--format=", *kept, *tail])
        elif sub == "diff":
            if quiet and not patch:
                return
            if "--no-index" in flags:
                return  # it compares the two files it names, read as any program's named files are (unlisted)
            lists.append(["diff", "--name-only", "--no-relative", *kept, *tail])
        elif sub == "format-patch":
            if "--stdout" not in flags:
                return
            count = next((a for a in before if re.fullmatch(r"-\d+", a)), None)
            revs = [a for a in before if not a.startswith("-")]
            if count is None and len(revs) == 1 and ".." not in revs[0] and "--root" not in flags:
                revs = [revs[0] + "..HEAD"]  # format-patch REV is the commits since REV
            options = [a for a in kept if a.startswith("-") and a not in ("--stdout", "--root")]
            lists.append(["log", "--name-only", "--format=", *options, *revs, *tail])
        elif sub == "stash":
            if before[:1] != ["show"] or not patch:
                return
            refs = [a for a in before[1:] if not a.startswith("-")]
            if self.stashed and refs in ([], ["stash@{0}"], ["0"]):
                # The stash this call makes: the files it took (Classifier.git_discards).
                top, files = self.stashed[-1]
                for name in files:
                    if matching(relative(os.path.join(top, name), top, self.root)[0], self.resources):
                        self.add(read, os.path.join(top, name), cwd, text)
                return
            if self.git(cwd, "rev-parse", "--verify", "--quiet", "refs/stash") is False:
                return  # no stash: it stops with an error and prints nothing
            lists.append(["stash", "show", "--name-only", *refs])
        elif sub == "status":
            verbose = sum(a.count("v") for a in before if re.fullmatch(r"-v+", a)) + before.count("--verbose")
            if not verbose:
                return
            lists.append(["diff", "--cached", "--name-only", "--no-relative"])
            if verbose > 1:
                lists.append(["diff", "--name-only", "--no-relative"])
        elif sub == "add":
            if not flags & {"-p", "--patch", "-i", "--interactive", "-e", "--edit"}:
                return
            words = [a for a in before if not a.startswith("-")] + paths
            lists.append(["diff", "--name-only", "--no-relative", "--", *words])
        top = self.git(cwd, "rev-parse", "--show-toplevel")
        if not isinstance(top, str):
            return  # not in a repository: the command stops with an error and prints nothing
        top = self.as_spelled(top.strip(), cwd)
        found = []
        for listing in lists:
            listed = self.git(cwd, "-c", "core.quotepath=off", *listing[:1], *(["--no-ext-diff"] if listing[0] in (
                "log", "show", "diff") else []), *listing[1:])
            if not isinstance(listed, str):
                self.add_unknown(text, "git could not list which files this prints the changes of, so Rulegate cannot "
                                 "tell whether it shows a file a rule keeps from being read; ask before running it")
                return
            found += [line for line in listed.splitlines() if line.strip()]
        for name in dict.fromkeys(found):
            full = os.path.join(top, name)
            if matching(relative(full, top, self.root)[0], self.resources):
                self.add(read, full, cwd, text)

    def git_bundle(self, args, cwd, text):
        """`git bundle create FILE REVS` writes every file of those commits' history into FILE: a read of each such
        file a rule singles out, and FILE carries them (self.carries), so copying FILE off the machine sends them."""
        words = [a for a in args if not a.startswith("-") or a in ("--all", "--branches", "--tags")]
        if not words:
            return
        out, revs = words[0], [a for a in words[1:]] or ["HEAD"]
        if out == "-":
            out = None
        listed = self.git(cwd, "-c", "core.quotepath=off", "log", *revs, "--name-only", "--format=")
        if not isinstance(listed, str):
            self.add_unknown(text, "git could not list the files the bundle holds; ask before running it")
            return
        top = self.git(cwd, "rev-parse", "--show-toplevel")
        top = self.as_spelled(top.strip(), cwd) if isinstance(top, str) else cwd
        files = [os.path.join(top, n) for n in dict.fromkeys(line for line in listed.splitlines() if line.strip())]
        read = self.kind_for_tool("Read")
        kept = [f for f in files if matching(relative(f, top, self.root)[0], self.resources)]
        for full in kept:
            if read:
                self.add(read, full, cwd, text)
        if out:
            self.carries[os.path.normpath(os.path.join(cwd, os.path.expanduser(out)))] = kept + [top]

    def git_grep(self, args, cwd, text, depth):
        """`git grep PATTERN [REV...] [-- PATH...]` reads the files git tracks there (and the untracked ones
        with --untracked, or a folder's files with --no-index): see search_reads."""
        read = self.kind_for_tool("Read")
        if not read:
            return
        options, words, rest = [], [], list(args)
        values = {"-e", "-f", "-A", "-B", "-C", "-m", "--max-count", "--max-depth", "--threads", "-O",
                  "--open-files-in-pager", "--after-context", "--before-context", "--context"}
        dashed = None
        while rest:
            word = rest.pop(0)
            if word == "--":
                dashed = rest
                break
            if word.startswith("--"):
                name, eq, value = word.partition("=")
                options.append((name, value if eq else (rest.pop(0) if name in values and rest else "")))
            elif word.startswith("-") and len(word) > 1:
                if word[:2] in values:
                    options.append((word[:2], word[2:] or (rest.pop(0) if rest else "")))
                else:
                    options += [("-" + ch, "") for ch in word[1:]]
            else:
                words.append(word)
        names = [n for n, _ in options]
        pager = [v for n, v in options if n in ("-O", "--open-files-in-pager")]
        if pager:
            self.later(pager[0] or "less", cwd, depth)
        given = [v for n, v in options if n == "-e"]
        for file in [v for n, v in options if n == "-f"]:
            self.add(read, file, cwd, text)
        if not given and not any(n == "-f" for n in names) and words:
            given, words = [words[0]], words[1:]
        revs = [w for w in words if dashed is None and self.is_commit(w, cwd)]
        specs = (dashed or []) + [w for w in words if w not in revs]
        pattern = given[0] if len(given) == 1 and "-f" not in names else None
        common = dict(pattern=pattern, ignore_case="-i" in names or "--ignore-case" in names,
                      fixed="-F" in names or "--fixed-strings" in names,
                      invert="-v" in names or "--invert-match" in names)
        if "--no-index" in names:
            self.search_reads(read, specs or ["."], cwd, text, hidden=True,
                              ignored="--exclude-standard" not in names, **common)
            return
        for spec in specs or ["."]:
            self.add(read, spec, cwd, text, subtree=False)
        if not self.resources:
            return
        listed = set()
        for rev in revs:
            found = self.git(cwd, "ls-tree", "-r", "--name-only", "-z", "--full-tree", rev, "--", *specs)
            top = self.git(cwd, "rev-parse", "--show-toplevel")
            listed |= {(os.path.join(top.strip(), p), True) for p in (found or "").split("\0") if p and top}
        if not revs or "--cached" in names:
            more = ["--others", "--exclude-standard"] if "--untracked" in names else []
            found = self.git(cwd, "ls-files", "-z", "--cached", *more, "--", *specs)
            listed |= {(os.path.normpath(os.path.join(cwd, p)), False) for p in (found or "").split("\0") if p}
        for full, old in sorted(listed):
            rel, _ = relative(full, self.root, self.root, case=False)
            if not matching(rel, self.resources):
                continue
            if not old and not common["invert"] and pattern is not None and \
                    self.matches_no_line(pattern, full, common["ignore_case"], False, common["fixed"]):
                continue
            self.add(read, full, cwd, text)

    def git_config(self, args, cwd=".", depth=0):
        """Note an alias or a hook folder `git config` sets in this call. A setting that names a program
        git runs (core.fsmonitor, core.editor, diff.external ...) is read as that program's command line
        here: it stays set, and later git commands, in this call or a later one, run it."""
        files = {"--file", "-f", "--blob"}
        words = [a for i, a in enumerate(args) if not a.startswith("-") and not (i and args[i - 1] in files)]
        if words[:1] in (["set"], ["--add"]):
            words = words[1:]
        if len(words) >= 2:
            self.git_settings[words[0].lower()] = words[1]
            if GIT_RUNS_SETTING.match(words[0].lower()):
                self.git_setting_runs(words[0], words[1], cwd, depth)

    def git_environment(self, prefix, tokens, cwd, depth):
        """Variables set for a git command that name a program it runs (GIT_EDITOR, GIT_PAGER,
        GIT_SSH_COMMAND, GIT_EXTERNAL_DIFF, EDITOR ...), on its line or exported earlier in the call, are
        read as that program's command line, as `git -c core.editor=...` is."""
        given = {}
        for word in prefix:
            if word == tokens[0] or os.path.basename(word) == "git":
                break
            if ASSIGNMENT.match(word):
                name, _, value = word.partition("=")
                given[name] = value
        for name in sorted(set(given) | {n for n in self.variables if n in GIT_ENV_RUNS or n.startswith("GIT_CONFIG")}):
            if name not in GIT_ENV_RUNS and not name.startswith("GIT_CONFIG") and name != "GIT_EXEC_PATH":
                continue
            value = given[name] if name in given else self.value(name, cwd)
            if name.startswith("GIT_CONFIG") and not name.startswith("GIT_CONFIG_VALUE_"):
                if name in ("GIT_CONFIG_PARAMETERS", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM"):
                    self.add_unknown(" ".join(prefix), f"{name} gives git settings Rulegate does not read; ask before "
                                     "running it")
                continue
            if name == "GIT_EXEC_PATH":
                self.add_unknown(" ".join(prefix), "GIT_EXEC_PATH makes git run its commands from another folder; "
                                 "ask before running it")
                continue
            if value is None or any(ch in value for ch in "$`"):
                self.add_unknown(" ".join(prefix), f"{name} names a program git runs, and what it holds is only "
                                 "known when the command runs; ask before running it")
                continue
            self.git_setting_runs(name, value, cwd, depth)

    def git_setting_runs(self, key, value, cwd, depth):
        """A setting given with git -c that names a program git runs: read the program's command line."""
        value = value.strip()
        if not value or value.lower() in ("true", "false", "yes", "no", "on", "off", "0", "1"):
            return
        self.later(value[1:] if value.startswith("!") else value, cwd, depth)

    def git_hooks(self, settings, cwd, depth):
        """Read the hooks a git command may run, when they were written in this call or earlier in the session."""
        written = set(self.written) | self.session_written()
        if not written:
            return
        folder = settings.get("core.hookspath")
        if folder is None:
            found = self.git(cwd, "config", "--get", "core.hooksPath")
            folder = found.strip() if found else None
        if folder:
            top = self.git(cwd, "rev-parse", "--show-toplevel")
            base = top.strip() if top else cwd
            folders = [os.path.normpath(os.path.join(base, os.path.expanduser(folder))),
                       os.path.normpath(os.path.join(cwd, os.path.expanduser(folder)))]
        else:
            found = self.git(cwd, "rev-parse", "--git-path", "hooks")
            folders = [os.path.normpath(os.path.join(cwd, found.strip()))] if found else []
            folders.append(os.path.normpath(os.path.join(cwd, ".git", "hooks")))
        for full in sorted(written):
            if os.path.dirname(full) not in folders or full.endswith(".sample"):
                continue
            if os.path.basename(full) not in GIT_HOOKS:
                continue
            first = len(self.actions)
            if not self.script([full], cwd, depth, False):
                self.script([full], cwd, depth, True)
            self.unsure.update(range(first, len(self.actions)))

    def git_changes(self, sub, args, cwd, text):
        """git commands that change files in the work tree that only git knows (pull, merge, checkout
        BRANCH, stash pop ...): a change over the whole repository, so backups in it are stale."""
        if any(a in ("-h", "--help") for a in args):
            return
        if sub in ("apply",) and any(a in ("--check", "--stat", "--numstat", "--summary", "--cached") for a in args):
            return
        if sub in ("checkout", "switch"):
            named = [a for a in args if not a.startswith("-")]
            creates = any(a in ("-b", "-B", "-c", "-C", "--orphan", "--create", "--force-create") for a in args)
            if not named or (creates and len(named) <= 1):
                return
            if "--" in args and sub == "checkout":
                return  # git checkout [TREE] -- PATHS: git_discards reads it
        elif sub == "stash":
            step = next((a for a in args if not a.startswith("-")), "push")
            if step not in ("pop", "apply", "branch"):
                return
        elif sub == "reset":
            if not any(a in ("--hard", "--merge", "--keep") for a in args):
                return
        elif sub not in GIT_CHANGES:
            return
        if sub in ("apply", "am"):
            values = {"-p", "--directory", "--exclude", "--include", "-C", "--whitespace", "--build-fake-ancestor"}
            files = [a for i, a in enumerate(args) if not a.startswith("-") and not (i and args[i - 1] in values)]
            if sub == "am" and any(a in ("--abort", "--quit", "--skip", "--continue", "--resolved", "-r",
                                         "--show-current-patch") for a in args):
                files = None
            if files is not None:
                body, stdin_file, producer = getattr(self, "git_input", (None, None, None))
                diff = self.work_tree_diff(files[:1], body, stdin_file, producer, cwd)
                source = self.patch_text(files[:1], body, stdin_file, producer, cwd)
                if source is None and diff:
                    source = self.patch_text([], None, None, diff[0], diff[1])
                strip = 1
                for i, a in enumerate(args):
                    if a.startswith("-p") and a[2:].isdigit():
                        strip = int(a[2:])
                reverse = any(a in ("-R", "--reverse") for a in args)
                effects = patch_effects(source, strip, reverse) if source is not None else None
                if effects and diff and reverse != diff[2]:
                    # Undoing the diff of the work tree (`git diff | git apply -R`, `git diff -R | git apply`)
                    # throws its uncommitted changes away, as `git checkout -- FILE` does: each file loses them.
                    effects = [(path, "delete") for path, _ in effects]
                if effects is not None:
                    top = self.git(cwd, "rev-parse", "--show-toplevel")  # git reads patch paths from the top
                    self.apply_patch(effects, top.strip() if top else cwd, text)
                    return
        self.over_pending = (cwd, text)

    def changes_over(self, cwd, text):
        """A change to files in the repository that cannot be listed before it runs."""
        kind = self.kind_for_tool("Write")
        if not kind:
            return
        top = self.git(cwd, "rev-parse", "--show-toplevel")
        where = top.strip() if top else cwd
        target, full = relative(where, cwd, self.root)
        if target.startswith("/") and (self.root + os.sep).startswith(full.rstrip(os.sep) + os.sep):
            where = self.root  # the repository is inside the folder git works in
        start = len(self.actions)
        self.add(kind, where, cwd, text, subtree=False)
        for action in self.actions[start:]:
            action.over = True

    def patch_paths(self, files, text, cwd, strip, args=()):
        """The files a patch changes, from its +++ and --- lines; None when it cannot be read."""
        if text is None:
            if not files:
                return None
            text = self.read_text(files[0], cwd)
        if text is None:
            return None
        for i, a in enumerate(args):
            if a.startswith("-p") and a[2:].isdigit():
                strip = int(a[2:])
            elif a in ("-p", "--strip") and i + 1 < len(args) and args[i + 1].isdigit():
                strip = int(args[i + 1])
            elif a.startswith("--strip=") and a[8:].isdigit():
                strip = int(a[8:])
        found = []
        for line in text.split("\n"):
            if line.startswith(("+++ ", "--- ", "rename to ", "rename from ", "copy to ")):
                name = line.split(" ", 2)[-1] if line.startswith(("rename", "copy")) else line[4:]
                name = name.split("\t")[0].strip()
                if name == "/dev/null" or not name:
                    continue
                if not line.startswith(("rename", "copy")):
                    parts = name.split("/")
                    name = "/".join(parts[strip:]) if strip < len(parts) else parts[-1]
                if name and name not in found:
                    found.append(name)
        return found or None

    def work_tree_diff(self, files, body, stdin_file, producer, cwd):
        """(git diff words, folder, reversed) when the patch a command applies is the output of `git diff`
        of the work tree: piped into it, or written to the patch file earlier in this call. None otherwise."""
        words, at = None, cwd
        if files or stdin_file:
            full = os.path.normpath(os.path.join(cwd, os.path.expanduser((files or [stdin_file])[0])))
            if full in self.diff_outputs:
                words, at = self.diff_outputs[full]
        elif producer and body is None:
            words = strip_wrappers(producer)
        if not words or os.path.basename(words[0]) != "git":
            return None
        listed, at = take_global_options(words, at)
        if listed[1:2] != ["diff"] or "--cached" in listed or "--staged" in listed:
            return None
        return listed, at, "-R" in listed

    def patch_text(self, files, body, stdin_file, producer, cwd):
        """The text of the patch a command applies: a file it names, a here-document, a file after `<`,
        or the output of a `git diff` / `git format-patch --stdout` / `cat FILE` piped into it."""
        if files:
            return self.read_text(files[0], cwd)
        if body is not None:
            return body
        if stdin_file is not None:
            return self.read_text(stdin_file, cwd)
        if producer:
            words = strip_wrappers(producer)
            program = os.path.basename(words[0]) if words else ""
            if program == "cat" and len(words) == 2:
                return self.read_text(words[1], cwd)
            if program == "git":
                listed, at = take_global_options(words, cwd)
                if len(listed) > 1 and listed[1] in ("diff", "show", "format-patch", "stash"):
                    rest = [w for w in listed[2:] if not w.startswith(("--output", "--ext-diff", "--textconv"))]
                    if listed[1] == "format-patch" and "--stdout" not in rest:
                        return None
                    if listed[1] == "stash" and rest[:1] != ["show"]:
                        return None
                    head = ["stash", "show", "-p"] if listed[1] == "stash" else [listed[1]]
                    rest = rest[1:] if listed[1] == "stash" else rest
                    shown = self.git(at, "-c", "diff.external=", "--no-pager", *head, "--no-color", "--no-ext-diff",
                                     "--no-textconv", *rest)
                    return shown if isinstance(shown, str) else None
        return None

    def apply_patch(self, effects, cwd, text):
        """Add what a patch does to each file: a removed file is the delete `rm FILE` is, a file it takes
        every line out of loses what it held (as writing over it does), and every file is written."""
        kind = self.kind_for_tool("Write")
        for path, effect in effects:
            if effect == "delete":
                for found, _, _ in self.match(["rm", path]):
                    self.add(found["id"], path, cwd, text)
            elif effect in ("empty", "trim"):
                # Taking lines out of a file of kept data deletes that much of it, as an Edit that does would.
                self.data_replaced([path], cwd, text)
            if kind and effect != "delete":
                self.add(kind, path, cwd, text)

    def runs_strings(self, prefix, tokens, cwd, depth, body, here, stdin_file, producer):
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

    def dvc_gc(self, tokens, cwd):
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

    def duckdb(self, tokens, cwd, body, here, stdin_file, producer):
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

    def sql_file_read(self, path, cwd, text):
        """A file a SQL shell reads (.read, .import, -init, input): a read of it."""
        read = self.kind_for_tool("Read")
        if read and path and "$" not in path and "`" not in path:
            self.add(read, path, cwd, text)

    def sql_names_files(self, sql, cwd, text):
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

    def sqlite_lines(self, lines, cwd, text, depth, level):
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

    def extracts(self, tokens, cwd, stdin_file):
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
                done = subprocess.run(listing[:-1] + [full], capture_output=True, text=True, timeout=5, cwd=cwd)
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

    def patch(self, tokens, cwd, body, stdin_file, producer=None):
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

    def is_commit(self, word, cwd):
        return bool(self.git(cwd, "rev-parse", "--verify", "--quiet", word + "^{commit}"))

    def git(self, cwd, *args):
        """git's output; False when git says this is no repository or the command fails, None when git cannot run."""
        try:
            done = subprocess.run(["git", "--no-optional-locks", "-c", "core.fsmonitor=false", *args], cwd=cwd,
                                  capture_output=True, text=True, timeout=5,
                                  env={**os.environ, "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0"})
        except (OSError, subprocess.SubprocessError):
            return None
        return done.stdout if done.returncode == 0 else False

    def nothing_to_rebase(self, args, cwd):
        """For `git pull` with a rebase: True when the branch has no commits of its own that the rebase would move
        (none ahead of what it pulls), or it has no upstream and names nothing to pull (git then pulls nothing).
        False when that is not known."""
        words = [a for a in args if not a.startswith("-")]
        if words and len(words) != 2:
            return False  # `git pull origin` (the remote's default) or several branches: not worked out
        if self.made_commits:
            return False  # an earlier command of this call makes commits, not there yet to be counted
        if self.git(cwd, "symbolic-ref", "-q", "HEAD") in (None, False):
            return False  # a detached HEAD
        if words:
            remote, branch = words
            ref = f"refs/remotes/{remote}/{branch.split(':', 1)[0]}"
            if not self.git(cwd, "rev-parse", "--verify", "-q", ref):
                return False  # not fetched yet: what it would rebase onto is not known
        else:
            if not self.git(cwd, "rev-parse", "--verify", "-q", "HEAD"):
                return False
            if self.git(cwd, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}") is False:
                return True  # no upstream: git stops, asking which branch to pull
            ref = "@{upstream}"
        ahead = self.git(cwd, "rev-list", "--count", f"{ref}..HEAD")
        return isinstance(ahead, str) and ahead.strip() == "0"

    CARRIED_LIMIT = 20  # files a push or pull request is read as carrying out, at most, of those a rule singles out

    def push_carries(self, cwd, text, base=None):
        """A push or a pull request carries what the branch has that the remote does not: the files changed
        between where the branch left the remote (its upstream, or `base`, or the remote's default branch) and
        HEAD, or every tracked file when the remote has none of it. Each such file a rule on copying data off
        the machine singles out (patient records a commit added) is that copy; files git does not track
        (ignored data/raw) never leave with it. Only rules for that kind of file apply (data_only)."""
        if "data.export" not in {k["id"] for k in self.kinds} or not self.resources:
            return
        top = self.git(cwd, "rev-parse", "--show-toplevel")
        if not top:
            return
        remote = set((self.git(cwd, "for-each-ref", "--format=%(refname:short)", "refs/remotes") or "").split())
        found = None
        if remote:
            upstream = self.git(cwd, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}")
            head = self.git(cwd, "symbolic-ref", "--short", "-q", "refs/remotes/origin/HEAD")
            names = ([f"origin/{base}", base] if base else []) + [(upstream or "").strip(), (head or "").strip(),
                                                                  "origin/main", "origin/master"]
            ref = next((n for n in names if n and n in remote), None)
            point = self.git(cwd, "merge-base", "HEAD", ref) if ref else None
            if point:
                found = self.git(cwd, "diff", "--name-only", "--diff-filter=d", "-z", point.strip(), "HEAD")
        if found is None or found is False:
            found = self.git(cwd, "ls-files", "-z", "--full-name")  # the remote has none of this branch
        if not found:
            return
        top, count = top.strip(), 0
        for name in found.split("\0"):
            if not name:
                continue
            path = os.path.join(top, name)
            target, _ = relative(path, cwd, self.root)
            if not matching(target, self.resources):
                continue
            if self.placeholder(cwd, name):
                continue  # an empty file that keeps a folder in git (data/raw/.keep) carries no data
            start = len(self.actions)
            self.add("data.export", path, cwd, text)
            for action in self.actions[start:]:
                action.data_only = True
            count += 1
            if count >= self.CARRIED_LIMIT:
                break

    PLACEHOLDERS = {".keep", ".gitkeep", ".placeholder", ".empty"}
    PLACEHOLDER_SIZE = 256  # bytes a .keep file may hold (a comment saying why it is there) and still be one

    def placeholder(self, cwd, name):
        """True when the committed file `name` (from the top of the repository) is empty, or is a small .keep or
        .gitkeep file: it only keeps its folder in git. A file git cannot size (not committed) is not one."""
        size = self.git(cwd, "cat-file", "-s", f"HEAD:{name}")
        if not isinstance(size, str) or not size.strip().isdigit():
            return False
        size = int(size.strip())
        return size == 0 or (os.path.basename(name) in self.PLACEHOLDERS and size <= self.PLACEHOLDER_SIZE)

    def pull_request(self, tokens, cwd):
        """`gh pr create` sends the branch's commits to the remote as a push does: read as `git push` (a rule that
        wants the tests first meets it), and as the copy of the files it carries. `gh pr merge` changes the
        remote's branch as a push does, so push rules meet it too."""
        text = " ".join(tokens)
        found = self.match(["git", "push"])
        for kind, _, _ in found:
            self.add(kind["id"], ".", cwd, text)
        if not found and "publish" in {k["id"] for k in self.kinds}:
            self.add("publish", ".", cwd, text)
        if [t for t in tokens[1:] if not t.startswith("-")][1:2] == ["merge"]:
            return  # it merges commits the remote has already; no file leaves this machine
        base = None
        for at, word in enumerate(tokens):
            name, eq, value = word.partition("=")
            if name in ("-B", "--base"):
                base = value if eq else (tokens[at + 1] if at + 1 < len(tokens) else None)
        self.push_carries(cwd, text, base)

    # --- actions ------------------------------------------------------------

    def names_guarded_path(self, tokens, cwd):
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
                              for w in words):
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

    def guarded(self, target, full):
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

    def in_force(self, kind, targets):
        """True when a rule that forbids, asks about or requires a step before `kind` reaches one of the targets."""
        for target in targets:
            resources = matching(target, self.resources)
            params = {"scope": gate.scope_of(self.db, target), "kind": kind, "target": target, "subtree": False,
                      "resources": resources, "all_resources": resources, "destinations": []}
            for rule in self.db.execute(gate.APPLICABLE, params):
                if rule["effect"] in gate.RESTRICTIVE and not rule["superseded_by"]:
                    return True
        return False

    def named_after_kind(self, tokens, cwd=None):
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

    def add(self, kind, raw_path, cwd, text, unknown="", subtree=None, _followed=False, follow=False):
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

    def made_in_call(self, full):
        """True when an earlier command of this call writes the path or something inside it, or the path is
        inside a folder it makes (the call's own files, there by the time the delete runs)."""
        inside = full.rstrip(os.sep) + os.sep
        return any(w == full or w.startswith(inside) or full.startswith(w.rstrip(os.sep) + os.sep)
                   for w in self.written)

    def files_held(self, kind, target, full, subtree):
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

    def clean_before(self, kind, target, full, exists, subtree):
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

    def own_changes_only(self, path, top):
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

    def same_rules_outside(self, target, place, subtree):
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

    def add_unknown(self, text, reason):
        self.actions.append(Action("", "", True, [], [], False, reason, self.shown(text), after=list(self.assured)))

    def replaced(self, paths, cwd, text):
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

    def data_replaced(self, paths, cwd, text):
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

    def other_links(self, full):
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

    def delete_forbidden(self, kind, target):
        """True when a rule forbids this delete for the kind of file the target is (customer data)."""
        resources = matching(target, self.resources)
        if not resources:
            return False
        params = {"scope": gate.scope_of(self.db, target), "kind": kind, "target": target, "subtree": False,
                  "resources": resources, "all_resources": resources, "destinations": []}
        return any(rule["effect"] == "forbid" and rule["narrowed"] and not rule["superseded_by"]
                   for rule in self.db.execute(gate.APPLICABLE, params))

    def rewrites(self, tokens, cwd, producer, stdin_file, body, here):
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

    def resource_kinds(self, target, folder):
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

# Test runners and the files they load.
JS_TEST_RUNNERS = {"jest", "vitest", "mocha", "ava", "jasmine", "karma", "playwright", "cypress", "tap", "uvu"}
JS_EXTENSIONS = {".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts"}
TEST_FILES_PYTHON = ("conftest.py", "test_*.py", "*_test.py", "tests.py")
TEST_FILES_JS = tuple(f"{stem}{ext}" for ext in JS_EXTENSIONS for stem in
                      ("*.test", "*.spec", "*.config", "jest.setup", "setupTests", "vitest.setup", "*.setup",
                       "test", "tests"))

# --- shell syntax ---------------------------------------------------------------


def substitute_known(command):
    """Fill in a command substitution whose output is known from the line itself.

    `rm -rf $(echo dist)` is `rm -rf dist`, and `$(mktemp -d)` is a new folder in the temporary
    folder. Any other `$(...)` is left as it is, so the part it stands for stays unknown.
    """
    import tempfile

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
        elif command.startswith("$(", at) and not command.startswith("$((", at):
            end = command.find(")", at + 2)
            inside = command[at + 2:end] if end > 0 else ""
            value = None
            if end > 0 and not any(c in inside for c in "()$`;|&<>\\\"'"):
                words = inside.split()
                if words and words[0] == "echo" and len(words) > 1 and not words[1].startswith("-"):
                    value = " ".join(words[1:])
                elif words in (["mktemp"], ["mktemp", "-d"]):
                    value = os.path.join(tempfile.gettempdir(), MADE_BY_MKTEMP)
            if value is not None:
                out.append(value)
                at = end + 1
                continue
        out.append(ch)
        at += 1
    return "".join(out)


# A command substitution that prints one folder (Classifier.folder_printed works it out).
FOLDER_PRINTER = re.compile(r"\s*(?:pwd(?:\s+-[LP])*|git\s+(?:-C\s+\S+\s+)?rev-parse\s+--(?:show-toplevel|show-prefix|"
                            r"show-cdup|git-dir|absolute-git-dir|git-common-dir)|dirname\s+[^()`;|&<>]+|"
                            r"realpath\s+[^()`;|&<>]+|readlink\s+-f\s+[^()`;|&<>]+)\s*")


def quote_folder_substitutions(command):
    """Write `$(pwd)`, `$(git rev-parse --show-toplevel)`, `` `pwd` `` ... outside quotes as "$(...)", and the
    folder a cd or pushd outside quotes is given as `$(...)` too, so each stays one word the reader can fill in
    (Classifier.fill_folders), or know it cannot. Outside quotes the shell splits the output into words; a folder
    printed by these commands is one word."""
    out, at, quote = [], 0, None
    while at < len(command):
        ch = command[at]
        if quote == "'":
            quote = None if ch == "'" else quote
        elif ch == "\\":
            out.append(command[at:at + 2])
            at += 2
            continue
        elif ch == "'" and quote is None:
            quote = "'"
        elif ch == '"':
            quote = None if quote == '"' else '"'
        elif (command.startswith("$(", at) and not command.startswith("$((", at)) or ch == "`":
            if ch == "`":
                end = command.find("`", at + 1)
                inner = command[at + 1:end] if end > 0 else None
            else:
                depth, end, inside = 0, -1, None
                for i in range(at + 1, len(command)):
                    c = command[i]
                    if inside:
                        inside = None if c == inside else inside
                    elif c in "'\"":
                        inside = c
                    elif c == "(":
                        depth += 1
                    elif c == ")":
                        depth -= 1
                        if depth == 0:
                            end = i
                            break
                inner = command[at + 2:end] if end > 0 else None
            if inner is not None and "`" not in inner:
                folder = FOLDER_PRINTER.fullmatch(inner) is not None
                after_cd = quote is None and re.search(r"(?:^|[\s;&|(])(?:cd|pushd)\s+(?:\S*/)?$", "".join(out))
                if folder or after_cd:
                    word = "$(" + inner + ")"
                    out.append(word if quote == '"' else '"' + word + '"')
                    at = end + 1
                    continue
        out.append(ch)
        at += 1
    return "".join(out)


def made_by_mktemp(full):
    """True for the path `$(mktemp)` or `$(mktemp -d)` stands for in this call (substitute_known), or one inside it."""
    import tempfile
    made = os.path.join(tempfile.gettempdir(), MADE_BY_MKTEMP)
    for place in {made, os.path.realpath(os.path.dirname(made)) + os.sep + MADE_BY_MKTEMP}:
        if full == place or full.startswith(place + os.sep):
            return True
    return False


HEREDOC = re.compile(r"RULEGATEHEREDOC(\d+)")


def split_commands(command, bodies=None, quoted=None, functions=None, mark=False):
    """Yield (tokens, the separator after them) for each simple command.

    A here-document's body is put in `bodies` (and whether its end word was quoted in `quoted`), and its
    place on the line holds a placeholder word (HEREDOC), so a reader can tell which command it was
    given to. With `functions`, shell functions defined on the line are taken out into it. With `mark`,
    each $ or ` the shell expands carries a marker (LIVE or LIVE_QUOTED), so a reader can tell a
    variable in quotes from one the shell splits into words.
    """
    text = drop_heredoc_bodies(command, bodies, quoted)
    if functions is not None:
        text = take_functions(text, functions)
    if mark:
        text = mark_expansions(text)
    lexer = shlex.shlex(text, posix=True, punctuation_chars=";&|()<>")
    lexer.whitespace_split = True
    lexer.commenters = ""
    current = []
    for word in lexer:
        # The lexer joins punctuation that touches into one word, so `); rm x` or `&&(` hide a
        # separator; split such a run into the shell's own operators first.
        pieces = operators(word) if word and all(ch in ";&|()<>" for ch in word) else [word]
        if mark:
            pieces = [w for piece in pieces for w in brace_words(piece)]
        for token in pieces:
            if token in SEPARATORS:
                if current or token in ("(", ")"):
                    # Brackets are yielded even with no command before them, so a reader can tell
                    # where a subshell starts and ends.
                    yield current, token
                current = []
            else:
                current.append(token)
    if current:
        yield current, None


def quoted_substitutions(tokens):
    """The commands of the command substitutions inside double quotes in these words ("$(cat x)", "`cat x`"),
    which mark_expansions marked with LIVE_QUOTED; the lexer leaves them inside one word."""
    found = []
    for token in tokens:
        at = 0
        while True:
            at = token.find(LIVE_QUOTED, at)
            if at < 0:
                break
            rest = token[at + 1:]
            if rest.startswith("$(") and not rest.startswith("$(("):
                depth, end, quote = 0, None, None
                for i, ch in enumerate(rest[1:], 1):
                    if quote:
                        quote = None if ch == quote else quote
                    elif ch in "'\"":
                        quote = ch
                    elif ch == "(":
                        depth += 1
                    elif ch == ")":
                        depth -= 1
                        if depth == 0:
                            end = i
                            break
                if end is not None:
                    found.append(rest[2:end])
                    at += end
            elif rest.startswith("`"):
                end = rest.find("`", 1)
                if end > 0:
                    found.append(rest[1:end])
                    at += end
            at += 1
    return [inner.replace(LIVE, "").replace(LIVE_QUOTED, "").strip() for inner in found
            if inner.replace(LIVE, "").replace(LIVE_QUOTED, "").strip()]


def quote_states(text):
    """For each character: None outside quotes, or the quote it is inside."""
    states, quote, at = [], None, 0
    while at < len(text):
        ch = text[at]
        states.append(quote)
        if ch == "\\" and quote != "'":
            if at + 1 < len(text):
                states.append(quote)
            at += 2
            continue
        if quote is None and ch in "'\"":
            quote = ch
        elif ch == quote:
            quote = None
        at += 1
    return states[:len(text)]


def mark_expansions(text):
    """Put LIVE before each $ or ` the shell expands outside quotes, and LIVE_QUOTED before one in double quotes.

    Braces and commas outside quotes are swapped for BRACE marks, so brace_words can tell `{a,b}`,
    which the shell expands, from `"{a,b}"` or `\\{a,b}`, which it does not. `${NAME}` keeps its braces.
    """
    out, quote, at = [], None, 0
    while at < len(text):
        ch = text[at]
        if ch == "\\" and quote != "'":
            out.append(text[at:at + 2])
            at += 2
            continue
        if quote is None and ch in "'\"":
            quote = ch
        elif ch == quote:
            quote = None
        elif quote != "'" and (ch == "`" or (ch == "$" and at + 1 < len(text) and re.match(r"[\w{@*#?$!(-]", text[at + 1]))):
            out.append(LIVE if quote is None else LIVE_QUOTED)
            if ch == "$" and text[at + 1] == "{":
                end = text.find("}", at + 2)
                end = len(text) - 1 if end < 0 else end
                out.append(text[at:end + 1])
                at = end + 1
                continue
        elif quote is None and ch in BRACE_MARKS:
            out.append(BRACE_MARKS[ch])
            at += 1
            continue
        out.append(ch)
        at += 1
    return "".join(out)


# Unquoted { , } on a marked line (see mark_expansions), and the most words one brace expansion may make
# before the command is asked about instead.
BRACE_MARKS = {"{": "", ",": "", "}": ""}
BRACE_TEXT = {mark: ch for ch, mark in BRACE_MARKS.items()}
BRACE_OPEN, BRACE_COMMA, BRACE_CLOSE = BRACE_MARKS["{"], BRACE_MARKS[","], BRACE_MARKS["}"]
BRACE_LIMIT = 1000
BRACE_SEQUENCE = re.compile(r"^(?:([+-]?\d+)\.\.([+-]?\d+)|([A-Za-z])\.\.([A-Za-z]))(?:\.\.([+-]?\d+))?$")


def brace_words(word):
    """The words bash's brace expansion makes of one word: `{data,build}` gives data and build, `a{,.bak}`
    gives a and a.bak, `x{1..3}` gives x1 x2 x3, and nested braces work as in bash. A brace with no comma
    and no sequence in it (`{}`, `stash@{0}`) stays as it is. Raises ValueError when it would make too many."""
    if BRACE_OPEN not in word:
        return [restore_braces(word)]
    found = []
    pending = [word]
    while pending:
        current = pending.pop()
        parts = first_brace(current)
        if parts is None:
            found.append(restore_braces(current))
        else:
            prefix, choices, suffix = parts
            pending += [prefix + choice + suffix for choice in reversed(choices)]
        if len(found) + len(pending) > BRACE_LIMIT:
            raise ValueError(f"the braces in {restore_braces(word)} make more than {BRACE_LIMIT} words")
    return [w for w in found if w]  # an empty word a brace makes (`{,}`) is no word at all


def restore_braces(word):
    return "".join(BRACE_TEXT.get(ch, ch) for ch in word)


def first_brace(word):
    """(text before, the choices, text after) for the first brace the shell expands, or None."""
    for start, ch in enumerate(word):
        if ch != BRACE_OPEN:
            continue
        depth, commas = 0, []
        for at in range(start, len(word)):
            if word[at] == BRACE_OPEN:
                depth += 1
            elif word[at] == BRACE_CLOSE:
                depth -= 1
                if depth == 0:
                    inside = word[start + 1:at]
                    if commas:
                        bounds = [start] + commas + [at]
                        choices = [word[a + 1:b] for a, b in zip(bounds, bounds[1:])]
                    else:
                        choices = brace_sequence(restore_braces(inside))
                    if choices is None:
                        break
                    return word[:start], choices, word[at + 1:]
            elif word[at] == BRACE_COMMA and depth == 1:
                commas.append(at)
    return None


def brace_sequence(text):
    """The words of `1..3`, `a..e`, `01..10` or `10..1..2`, or None when the text is no sequence."""
    match = BRACE_SEQUENCE.match(text)
    if not match:
        return None
    step = abs(int(match.group(5) or 1)) or 1
    if match.group(3):
        first, last = ord(match.group(3)), ord(match.group(4))
        if abs(last - first) // step + 1 > BRACE_LIMIT:
            raise ValueError(f"{{{text}}} makes more than {BRACE_LIMIT} words")
        values = range(first, last + (1 if last >= first else -1), step if last >= first else -step)
        return [chr(v) for v in values]
    first, last = int(match.group(1)), int(match.group(2))
    if abs(last - first) // step + 1 > BRACE_LIMIT:
        raise ValueError(f"{{{text}}} makes more than {BRACE_LIMIT} words")
    padded = any(re.match(r"^[+-]?0\d", g) for g in (match.group(1), match.group(2)))
    width = max(len(match.group(1).lstrip("+")), len(match.group(2).lstrip("+"))) if padded else 0
    values = range(first, last + (1 if last >= first else -1), step if last >= first else -step)
    return [str(v).zfill(width) if v >= 0 else "-" + str(-v).zfill(width - 1) for v in values]


FUNCTION = re.compile(r"(?:(?<=^)|(?<=[;&|(\s]))(?:function\s+([\w.:-]+)\s*(?:\(\s*\))?|([\w.:-]+)\s*\(\s*\))\s*\{(?=\s)")


def take_functions(text, functions):
    """Take shell functions defined in the text (`f() { ...; }`, `function f { ...; }`) out of it, into `functions`."""
    states = quote_states(text)
    out, at = [], 0
    for match in FUNCTION.finditer(text):
        if match.start() < at or states[match.start()] is not None:
            continue
        end = scripts.closing_brace(text, match.end())
        if end is None:
            continue
        out.append(text[at:match.start()] + " ")
        functions[match.group(1) or match.group(2)] = text[match.end():end]
        at = end + 1
    out.append(text[at:])
    return "".join(out)


def closing_bracket(text, at):
    """Where the ) that closes a bracket opened just before `at` is, minding quotes and inner brackets."""
    depth, quote = 1, None
    while at < len(text):
        ch = text[at]
        if quote:
            if ch == quote and (quote == "'" or text[at - 1] != "\\"):
                quote = None
        elif ch in "'\"":
            quote = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return at
        at += 1
    return None


def printed_text(command):
    """What a command prints, when the line itself says (echo a, printf 'x'); None otherwise."""
    try:
        parts = list(split_commands(command))
    except ValueError:
        return None
    if len(parts) != 1 or parts[0][1] is not None:
        return None
    return echo_text(parts[0][0])


def echo_text(tokens):
    """The text echo or printf writes, when it can be read from its words; None otherwise."""
    program = os.path.basename(tokens[0]) if tokens else ""
    if program not in ("echo", "printf") or len(tokens) < 2 or any(ch in w for w in tokens for ch in "$`"):
        return None
    words = tokens[1:]
    escapes = program == "printf" or "-e" in words
    words = [w for w in words if w not in ("-n", "-e", "-E")]
    text = None
    if program == "printf" and len(words) == 1 and "%" not in words[0]:
        text = words[0]
    elif program == "echo":
        text = " ".join(words) + "\n"
    if text is not None and escapes:
        text = text.replace("\\n", "\n").replace("\\t", "\t")
    return text


# The shell's operators, longest first, for splitting a run of punctuation the way the shell reads it.
OPERATORS = sorted(SEPARATORS | OUTPUT_REDIRECTS | {"<", "<<", "<<<", "<<-", ">&", "<&", "<>"}, key=len, reverse=True)


def operators(run):
    out, at = [], 0
    while at < len(run):
        piece = next(op for op in OPERATORS + list(run[at]) if run.startswith(op, at))
        out.append(piece)
        at += len(piece)
    return out


def drop_heredoc_bodies(command, bodies=None, quoted=None):
    """Remove here-document bodies, join continued lines, and turn unquoted line breaks into ';'.

    With `bodies`, each body is added to it and a placeholder word marks where it was given; `quoted`
    gets whether its end word was quoted (<<'EOF'), in which case the shell fills in nothing in it."""
    out, end, body, literal = [], None, [], False
    for line in command.split("\n"):
        if end is not None:
            if line.strip() == end:
                end = None
                if bodies is not None:
                    bodies.append("\n".join(body) + "\n")
                    if quoted is not None:
                        quoted.append(literal)
            else:
                body.append(line)
            continue
        match = re.search(r"(?<!<)<<(?!<)-?\s*(\\?['\"]?)([A-Za-z_][A-Za-z0-9_]*)['\"]?", line)  # not a here-string, <<<
        if match:
            end, body, literal = match.group(2), [], bool(match.group(1))
            mark = f" RULEGATEHEREDOC{len(bodies)} " if bodies is not None else ""
            line = line[: match.start()] + mark + line[match.end():]
        if out and out[-1].endswith("\\"):
            out[-1] = out[-1][:-1] + " " + line
        else:
            out.append(line)
    if end is not None and bodies is not None:
        # A here-document with no end word runs to the end of the command, as the shell reads it.
        bodies.append("\n".join(body) + ("\n" if body else ""))
        if quoted is not None:
            quoted.append(literal)
    text, result, quote = "\n".join(out), [], None
    for i, ch in enumerate(text):
        if quote:
            if ch == quote and (quote == "'" or text[i - 1] != "\\"):
                quote = None
        elif ch in "'\"":
            quote = ch
        elif ch == "\n":
            ch = " ; "
        result.append(ch)
    return "".join(result)


def take_redirects(tokens):
    """Split off redirections. Returns (the other tokens, [(operator, path)])."""
    kept, redirects, skip = [], [], False
    for i, token in enumerate(tokens):
        if skip:
            skip = False
            continue
        if token in OUTPUT_REDIRECTS or token == "<":
            if kept and kept[-1].isdigit():
                kept.pop()
            if i + 1 < len(tokens):
                redirects.append((token, tokens[i + 1]))
                skip = True
            continue
        if token == "<<<":
            if i + 1 < len(tokens):
                redirects.append((token, tokens[i + 1]))
                skip = True
            continue
        if token in {">&", "<&", "<>"}:
            if kept and kept[-1].isdigit():
                kept.pop()
            skip = True
            continue
        kept.append(token)
    return kept, redirects


def inline_code(tokens):
    """The code an interpreter is given on the command line (python -c CODE, node --eval CODE), or None."""
    found = scripts.inline_code(tokens)
    return found[0] if found else None


def code_arguments(tokens):
    """The words after the code an interpreter is given (python -c CODE a b gives a and b)."""
    found = scripts.inline_code(tokens)
    return [t for t in found[1] if t != "--"] if found else []


def xargs_parts(tokens):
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


def xargs_options(tokens):
    """The names of the options xargs is given before its command."""
    return [name for name, _ in xargs_parts(tokens)[0]]


# printf formats that print each word on its own: what ends a word, as typed on the command line.
PRINTF_EACH = {"%s\\n": "\n", "%s\\0": "\0", "%s ": " "}


def echoed_words(producer, xargs_tokens, cwd):
    """The words `echo a b | xargs ...` passes on: a and b. None when they cannot be read from the line.

    xargs splits what it reads at blanks, so a quoted "a b" is two files; with -0 it splits only at
    the zero byte that `printf '%s\\0' a b` puts after each word. Escapes (echo -e), other formats,
    variables and xargs options that change the splitting (-d, -I, -L, -E) make the words unknown.
    """
    if not producer:
        return None
    options = xargs_options(xargs_tokens)
    if any(t in ("-d", "--delimiter", "-L", "-E", "--max-lines", "-l", "-e", "--eof") for t in options):
        return None
    # With -I each input line is one word, blanks and all.
    lines = xargs_replace(xargs_tokens) is not None
    nul = any(t in ("-0", "--null") for t in options)
    program, words = os.path.basename(producer[0]), list(producer[1:])
    if program == "echo":
        while words and words[0] in ("-n", "-E"):
            words.pop(0)
        if nul:
            return None
    elif program == "printf" and words and words[0] in PRINTF_EACH:
        if (PRINTF_EACH[words.pop(0)] == "\0") != nul:
            return None
    else:
        return None
    if not words or words[0].startswith("-"):
        return None
    if any(ch in word for word in words for ch in "$`\\"):
        return None
    if lines and program == "echo":
        return [" ".join(words).strip()] or None
    out = []
    for word in words:
        for path in expand(word, cwd):
            out += [path] if nul or lines else path.split()
    return out or None


# What these Python calls do to the path they are given, as the shell command that does the same.
PYTHON_FILE_CALLS = {
    ("os", "remove"): ["rm"], ("os", "unlink"): ["rm"], ("os", "rmdir"): ["rmdir"],
    ("shutil", "rmtree"): ["rm", "-r"], ("Path", "unlink"): ["rm"], ("Path", "rmdir"): ["rmdir"],
}
SUBPROCESS_RUNS = {("subprocess", name) for name in ("run", "call", "check_call", "check_output", "Popen")}
# Calls that only look at a path: they change nothing, so code may test with them.
PYTHON_LOOKS = {("os.path", "isdir"), ("os.path", "isfile"), ("os.path", "exists"), ("os.path", "islink"),
                ("Path", "exists"), ("Path", "is_dir"), ("Path", "is_file")}


# Calls that delete files in the languages CODE_READERS knows. Code that makes one of them on a path
# Rulegate cannot read (a variable, a loop) asks instead of passing as an ordinary command.
DELETE_CALL = re.compile(r"\b(?:rmSync|unlinkSync|rmdirSync|rm|unlink|rmdir|rmtree|remove|removedirs|"
                         r"remove_tree|rm_rf|rm_r|rm_f|remove_dir|remove_entry|delete)\s*(?:\(|[$@]\w)")


# Methods of a file open() returns that change nothing beyond what opening it did.
FILE_METHODS = {"close", "read", "readline", "readlines", "write", "writelines", "flush"}


def python_file_commands(code, args=()):
    """The shell lines that do what a short piece of Python does, or None if it does anything else.

    Only code made of imports of os, shutil, pathlib, subprocess and sys, names given a text or one of
    the words after the code (sys.argv[1]), calls that delete or look at a path given that way, open() of such
    a path (mode w empties it, as `: >` does), and commands run with os.system or subprocess is read:
    `import shutil; shutil.rmtree('dist')` is `rm -r dist`, `os.system('rm -rf dist')` is that line.
    Both sides of an if count, as either may run. Anything else (a loop, a path built at run time,
    another call) returns None, and the code stays unknown.
    """
    import ast

    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError):
        return None
    names, commands, runs = {}, [], []

    def text(node):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.Name) and node.id in names:
            return names[node.id]
        if (isinstance(node, ast.Subscript) and isinstance(node.value, ast.Attribute) and node.value.attr == "argv"
                and isinstance(node.value.value, ast.Name) and node.value.value.id == "sys"
                and isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, int)
                and 1 <= node.slice.value <= len(args)):
            return args[node.slice.value - 1]  # python -c CODE a b: sys.argv[1] is a
        return None

    def owner(func):
        """("os", "remove") for os.remove, ("os.path", "isdir") for os.path.isdir, ("Path", "unlink") for
        Path('x').unlink, with the path for the last."""
        if not isinstance(func, ast.Attribute):
            return None, None
        base = func.value
        if isinstance(base, ast.Name) and base.id in ("os", "shutil", "subprocess"):
            return (base.id, func.attr), None
        if isinstance(base, ast.Attribute) and isinstance(base.value, ast.Name) and (base.value.id, base.attr) == ("os", "path"):
            return ("os.path", func.attr), None
        if isinstance(base, ast.Call) and not base.keywords and len(base.args) == 1:
            maker = base.func
            if (isinstance(maker, ast.Name) and maker.id == "Path") or (
                    isinstance(maker, ast.Attribute) and maker.attr == "Path" and isinstance(maker.value, ast.Name)
                    and maker.value.id == "pathlib"):
                return ("Path", func.attr), text(base.args[0])
        return None, None

    def constant(node):
        return isinstance(node, ast.Constant) and isinstance(node.value, (str, int, bool, type(None)))

    def opened(node, method=None):
        """The shell line that does to a file what open(path, mode) does: `: > f` for w when nothing is
        written (open(p, 'w').close() empties the file), new text written over it for w with a write, `: >> f`
        for a or +, and `cat f` for reading; None when the path or mode is not known."""
        if not node.args or len(node.args) > 2 or text(node.args[0]) is None:
            return None
        modes = [a for a in node.args[1:]] + [k.value for k in node.keywords if k.arg == "mode"]
        if any(k.arg not in ("mode", "encoding", "errors", "newline") or not constant(k.value) for k in node.keywords):
            return None
        if not all(isinstance(m, ast.Constant) and isinstance(m.value, str) for m in modes):
            return None
        mode, path = (modes[0].value if modes else "r"), shlex.quote(text(node.args[0]))
        if "w" in mode or "x" in mode:
            return scripts.write_over(text(node.args[0])) if method in ("write", "writelines") else f": > {path}"
        if "a" in mode or "+" in mode:
            return f": >> {path}"
        return f"cat -- {path}"

    def call(node):
        if not isinstance(node, ast.Call):
            return False
        func = node.func
        if (isinstance(func, ast.Attribute) and func.attr in FILE_METHODS and isinstance(func.value, ast.Call)
                and isinstance(func.value.func, ast.Name) and func.value.func.id == "open"):
            # open(p, "w").close(), open(p).read(): what happens to the file is what open does.
            if node.keywords or not all(constant(a) for a in node.args):
                return False
            method = func.attr
            node, func = func.value, func.value.func
        else:
            method = None
        if isinstance(func, ast.Name) and func.id == "open":
            line = opened(node, method)
            if line is None:
                return False
            runs.append(line)
            return True
        which, path = owner(node.func)
        if which is None:
            return False
        if which == ("os", "system") or which in SUBPROCESS_RUNS:
            # A command the code runs is read as that command.
            given = node.args[0] if len(node.args) == 1 else None
            flags = {k.arg: k.value for k in node.keywords}
            if given is None or any(k not in ("shell", "check", "capture_output", "text") for k in flags):
                return False
            if any(not (isinstance(v, ast.Constant) and isinstance(v.value, bool)) for v in flags.values()):
                return False
            shell = which == ("os", "system") or (flags.get("shell") is not None and flags["shell"].value)
            if shell:
                line = text(given)
            elif isinstance(given, (ast.List, ast.Tuple)) and all(text(e) is not None for e in given.elts):
                line = shlex.join(text(e) for e in given.elts)
            else:
                return False
            if line is None:
                return False
            runs.append(line)
            return True
        if which[0] != "Path":
            if len(node.args) != 1 or (node.keywords and which != ("shutil", "rmtree")):
                return False
            if any(k.arg != "ignore_errors" for k in node.keywords):
                return False
            path = text(node.args[0])
        elif node.args or node.keywords:
            if not (which == ("Path", "unlink") and not node.args and all(k.arg == "missing_ok" for k in node.keywords)):
                return False
        if path is None or path.startswith("-"):
            return False
        if which in PYTHON_LOOKS:
            return True
        if which in PYTHON_FILE_CALLS:
            commands.append(PYTHON_FILE_CALLS[which] + ["--", path])
            return True
        return False

    def expression(node):
        if isinstance(node, ast.IfExp):
            return expression(node.test) and expression(node.body) and expression(node.orelse)
        if isinstance(node, ast.BoolOp):
            return all(expression(v) for v in node.values)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            return expression(node.operand)
        return call(node)

    def statements(body):
        for node in body:
            if isinstance(node, ast.Import):
                if any(a.name not in ("os", "shutil", "pathlib", "subprocess", "sys") or a.asname for a in node.names):
                    return False
            elif isinstance(node, ast.ImportFrom):
                if node.module != "pathlib" or any(a.name != "Path" or a.asname for a in node.names):
                    return False
            elif isinstance(node, ast.Assign):
                value = text(node.value)
                if value is None or len(node.targets) != 1 or not isinstance(node.targets[0], ast.Name):
                    return False
                if node.targets[0].id in ("os", "shutil", "pathlib", "subprocess", "sys", "Path") or node.targets[0].id in names:
                    return False  # a name given two values could hold either one
                names[node.targets[0].id] = value
            elif isinstance(node, ast.Expr):
                if not expression(node.value):
                    return False
            elif isinstance(node, ast.If):
                if not (expression(node.test) and statements(node.body) and statements(node.orelse)):
                    return False
            else:
                return False
        return True

    if not statements(tree.body) or not (commands or runs):
        return None
    # The two sides of an if are either-or, so a path is deleted once, the widest way: rm -r over rm over rmdir.
    width = {"rmdir": 0, "rm": 1}
    widest = {}
    for words in commands:
        path, how = words[-1], words[:-2]
        score = 2 if "-r" in how else width[how[0]]
        if path not in widest or score > widest[path][0]:
            widest[path] = (score, words)
    return [shlex.join(words) for _, words in widest.values()] + runs


# --- code that only reads ------------------------------------------------------------------------------
#
# A one-liner that Rulegate can show reads files and changes nothing (print(open('x').read()),
# require('./package.json').name) is read as the reads of the files it names. Anything it cannot show
# that of is code that may change the files it names.

PY_SAFE_MODULES = {"json", "os", "sys", "pathlib", "re", "math", "collections", "itertools", "functools", "platform",
                   "pprint", "textwrap", "string", "datetime", "time", "csv", "tomllib", "base64", "hashlib",
                   "statistics", "decimal", "fractions", "uuid", "shlex", "glob", "fnmatch", "operator", "typing",
                   "keyword", "unicodedata", "difflib", "struct", "binascii", "zlib", "calendar", "heapq", "bisect",
                   "copy", "html", "locale", "sysconfig", "token", "ast", "pandas", "polars"}
PY_SAFE_CALLS = {"print", "len", "str", "int", "float", "bool", "list", "dict", "set", "tuple", "sorted", "reversed",
                 "sum", "min", "max", "abs", "round", "range", "enumerate", "zip", "map", "filter", "any", "all",
                 "repr", "type", "isinstance", "chr", "ord", "hex", "oct", "bin", "format", "divmod", "pow", "hash",
                 "iter", "next", "slice", "frozenset", "bytes", "dir", "ascii", "callable", "issubclass", "id", "Path",
                 "PurePath", "Counter", "defaultdict", "OrderedDict", "namedtuple", "deque", "Decimal", "Fraction"}
# Methods that change nothing outside the program: reading a file, looking at the disk, and text and data work.
PY_READ_METHODS = {
    "read", "readline", "readlines", "read_text", "read_bytes", "keys", "values", "items", "get", "split", "rsplit",
    "strip", "lstrip", "rstrip", "splitlines", "join", "format", "upper", "lower", "title", "capitalize", "casefold",
    "replace", "startswith", "endswith", "count", "index", "find", "rfind", "encode", "decode", "load", "loads",
    "dumps", "listdir", "getcwd", "exists", "isfile", "isdir", "islink", "getsize", "getmtime", "basename", "dirname",
    "abspath", "realpath", "relpath", "splitext", "normpath", "expanduser", "stat", "lstat", "iterdir", "glob",
    "rglob", "walk", "scandir", "is_file", "is_dir", "is_symlink", "resolve", "absolute", "match", "search",
    "findall", "finditer", "fullmatch", "sub", "subn", "compile", "escape", "group", "groups", "sqrt", "floor", "ceil",
    "log", "exp", "now", "today", "utcnow", "fromtimestamp", "strftime", "isoformat", "system", "python_version",
    "machine", "platform", "release", "node", "copy", "deepcopy", "append", "extend", "add", "update", "sort", "pop",
    "setdefault", "most_common", "hexdigest", "digest", "sha256", "sha1", "md5", "b64encode", "b64decode", "reader",
    "DictReader", "pformat", "pprint", "dedent", "indent", "fill", "wrap", "ljust", "rjust", "center", "zfill",
    "partition", "rpartition", "isdigit", "isalpha", "isalnum", "isspace", "fnmatch", "joinpath", "with_suffix",
    "with_name", "relative_to", "parts", "open", "cwd", "home", "parse", "dump", "literal_eval", "get_paths",
    "get_path", "unified_diff", "ndiff", "get_close_matches", "unpack", "crc32", "monthrange", "nlargest",
    "nsmallest", "insort", "bisect", "union", "intersection", "difference", "issubset", "issuperset", "flatten",
    "chain", "groupby", "product", "permutations", "combinations", "accumulate", "islice", "reduce", "itemgetter",
    "attrgetter", "mean", "median", "stdev", "date", "timedelta", "datetime", "strptime", "timestamp", "monotonic",
    "perf_counter", "ctime", "localtime", "gmtime", "fsdecode", "fsencode", "commonpath", "commonprefix",
    "samefile", "getatime", "getctime", "isabs", "ismount", "lexists", "splitdrive", "expandvars",
    # pandas and polars: loading a table from a file is a read of it; looking at the table changes nothing
    # (to_csv, write_csv and the other savers are not here: they write files).
    "read_csv", "read_parquet", "read_json", "read_excel", "read_table", "read_feather", "read_fwf", "read_ipc",
    "read_ndjson", "read_orc", "scan_csv", "scan_parquet", "scan_ndjson", "scan_ipc", "describe", "head", "tail",
    "info", "collect", "value_counts", "nunique", "unique", "isna", "isnull", "notna", "notnull", "dropna",
    "fillna", "sort_values", "sort_index", "select", "agg", "aggregate", "transpose", "corr", "cov", "quantile",
    "to_dict", "to_list", "tolist", "to_numpy", "to_dicts", "height", "width", "schema", "null_count", "drop",
    "astype", "cast", "reset_index", "set_index", "merge", "concat", "pivot", "melt", "sample", "std",
    "var", "cumsum", "diff", "explode", "duplicated", "drop_duplicates", "nlargest",
    "nsmallest", "shift", "clip", "abs", "between", "isin", "loc", "iloc", "lazy", "with_columns", "col", "lit",
    "len", "shape", "columns", "dtypes", "memory_usage"}
PY_BANNED = {"eval", "exec", "compile", "getattr", "setattr", "delattr", "globals", "locals", "vars", "breakpoint",
             "input", "memoryview", "environ", "getenv", "putenv", "popen", "spawn", "fork", "kill", "chdir",
             "builtins", "modules", "settrace", "setprofile", "exit", "stdout", "stderr", "stdin"}


def python_reads(code, args=()):
    """The texts a piece of Python names (each may be a file it reads), when the code surely changes no file
    and runs no program: imports of a few modules that only work on data, open() for reading, and calls that
    only read or look (PY_READ_METHODS). None for any other code."""
    import ast

    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError):
        return None
    imported = set()
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] not in PY_SAFE_MODULES:
                    return None
                imported.add(alias.asname or alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.level or (node.module or "").split(".")[0] not in PY_SAFE_MODULES:
                return None
            for alias in node.names:
                if alias.name.startswith("_") or alias.name in PY_BANNED or alias.name == "*":
                    return None
                imported.add(alias.asname or alias.name)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Global, ast.Nonlocal,
                               ast.Delete, ast.AsyncWith, ast.AsyncFor, ast.Await, ast.Yield, ast.YieldFrom)):
            return None
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("_") or node.attr in PY_BANNED or not isinstance(node.ctx, ast.Load):
                return None
        elif isinstance(node, ast.Name):
            if node.id.startswith("__") or node.id in PY_BANNED:
                return None
        elif isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name):
                if func.id == "open":
                    mode = node.args[1] if len(node.args) > 1 else next(
                        (k.value for k in node.keywords if k.arg == "mode"), None)
                    if mode is not None and not (isinstance(mode, ast.Constant) and isinstance(mode.value, str)
                                                 and set(mode.value) <= set("rbt")):
                        return None
                    if any(k.arg not in ("mode", "encoding", "errors", "newline") for k in node.keywords):
                        return None
                elif func.id not in PY_SAFE_CALLS and func.id not in imported:
                    return None
                elif func.id == "print" and any(k.arg == "file" for k in node.keywords):
                    return None
            elif isinstance(func, ast.Attribute):
                if func.attr not in PY_READ_METHODS and not (
                        func.attr in PY_SAFE_CALLS and isinstance(func.value, ast.Name) and func.value.id in imported):
                    return None  # pathlib.Path('src') and collections.Counter() are the calls Path() and Counter()
                if func.attr == "open":  # Path('x').open(mode)
                    mode = node.args[0] if node.args else next((k.value for k in node.keywords if k.arg == "mode"), None)
                    if mode is not None and not (isinstance(mode, ast.Constant) and isinstance(mode.value, str)
                                                 and set(mode.value) <= set("rbt")):
                        return None
                if func.attr == "replace" and len(node.args) < 2:
                    return None  # Path.replace(target) moves a file; str.replace(old, new) does not
                if func.attr == "system" and not (isinstance(func.value, ast.Name) and func.value.id == "platform"):
                    return None  # os.system runs a command; platform.system() names the system
            else:
                return None
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            found.append(node.value)
        elif (isinstance(node, ast.Subscript) and isinstance(node.value, ast.Attribute) and node.value.attr == "argv"
              and isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, int)
              and 1 <= node.slice.value <= len(args)):
            found.append(args[node.slice.value - 1])
    return found + list(args)


NODE_BANNED = re.compile(r"\b(?:write\w*|append\w*|unlink\w*|rm\w*|rmdir\w*|rename\w*|copy\w*|cp\w*|mkdir\w*|mkdtemp\w*|"
                         r"chmod\w*|chown\w*|lchown\w*|truncate\w*|ftruncate\w*|symlink\w*|link\w*|utimes\w*|lutimes\w*|"
                         r"open\w*|createWriteStream|exec\w*|spawn\w*|fork|eval|Function|child_process|vm|env|binding|"
                         r"dlopen|import|globalThis|global|constructor|prototype|__proto__|Reflect|Proxy|fetch|http|https|"
                         r"net|dgram|tls|worker_threads|cluster|setTimeout|setInterval|setImmediate|Deno|Bun|kill|exit|"
                         r"chdir|umask|promises|cache|module|exports|watch\w*|cpSync|emit|on|send)\b")
NODE_STRING = re.compile(r"""'(?:[^'\\\n]|\\.)*'|"(?:[^"\\\n]|\\.)*\"""")
NODE_SAFE_MODULES = {"fs", "node:fs", "path", "node:path", "os", "node:os", "util", "node:util"}


def node_reads(code, args=()):
    """The texts a piece of JavaScript names, when it surely changes no file and runs nothing: no template
    text, no call or name that writes, deletes, runs or loads code (NODE_BANNED), no setting of a property,
    and require() only of fs, path, os, util or a .json file. None for any other code."""
    if "`" in code:
        return None
    strings = [m.group(0)[1:-1] for m in NODE_STRING.finditer(code)]
    bare = NODE_STRING.sub('""', code)
    if NODE_BANNED.search(bare) or re.search(r"[\w\]\)]\s*(?:\.\s*\w+|\[[^\]]*\])\s*(?:[-+*/%&|^]|\*\*|<<|>>>?|\?\?|&&|\|\|)?=(?!=)", bare):
        return None
    if re.search(r"\+\+|--", bare):
        return None
    required = re.findall(r"""\brequire\s*\(\s*(['"])((?:(?!\1).)*)\1\s*\)""", code)
    if len(required) != len(re.findall(r"\brequire\b", bare)):
        return None
    for _, name in required:
        if name not in NODE_SAFE_MODULES and not name.endswith(".json"):
            return None
    return strings + [a for a in args]


PERL_RUBY_BANNED = re.compile(r"\b(?:system|exec|spawn|fork|qx|open|sysopen|unlink|rename|rmdir|mkdir|chmod|chown|"
                              r"truncate|link|symlink|utime|eval|do|require|use|load|syscall|kill|pipe|binmode|"
                              r"File|FileUtils|Dir|IO|Kernel|send|__send__|instance_eval|class_eval|define_method|"
                              r"ObjectSpace|Open3|Process|ENV|write|syswrite|select|socket|STDOUT|STDERR|reopen|"
                              r"remove_tree|rmtree|copy|move|glob|chdir|dbmopen|tie|unshift)\b|`|%x|\$0")


def perl_ruby_reads(code, args=()):
    """Perl or Ruby that only reads the lines it is given and prints (perl -ne 'print if /x/'): the words after
    it, which are the files it reads. None when the code may do anything else."""
    if PERL_RUBY_BANNED.search(code):
        return None
    return list(args)


READ_ONLY_READERS = {"python": python_reads, "node": node_reads, "perl": perl_ruby_reads, "ruby": perl_ruby_reads}
# Code that writes to a file, in the languages Rulegate reads: a write call, or an open() to write.
WRITE_CALL = re.compile(r"\b(?:write\w*|Write\w*|append\w*|truncate\w*|ftruncate\w*|createWriteStream|syswrite|"
                        r"rename\w*|copyFile\w*|cpSync|move|replace|print\s*\{?\s*\$?[A-Z]\w*\}?\s)|"
                        r"\bopen\s*\(?[^;\n]*?['\"]\s*(?:\+?[<>]|>>|[wax]|r\+)[bt+]*\s*['\"]|"
                        r"\bopen\s*\(?[^;\n]*?,\s*['\"][>+]|\$_\s*=")


def in_place(tokens, language):
    """True when perl or ruby is told to write what it prints back over the files it reads (-i, -pi, -i.bak)."""
    if language not in ("perl", "ruby"):
        return False
    for token in tokens[1:]:
        if token == "--" or not token.startswith("-") or token.startswith("--"):
            if token in ("-e", "-E") or not token.startswith("-"):
                break
            continue
        letters = token[1:]
        for at, letter in enumerate(letters):
            if letter == "i":
                return True
            if letter in "eEIMmlrC0":
                break
    return False


# A path in a string of JavaScript or Perl: plain characters only, so nothing in it is worked out at run time.
_QUOTED_PATH = r"""(?:(?P<quote>['"])(?P<path>[\w./+@%,:-]+)(?P=quote)|(?P<argv>process\.argv\[(?P<at>[0-9])\]|ARGV\[(?P<ruby_at>[0-9])\]))"""
NODE_FS = re.compile(r"""(?:require\(\s*['"](?:node:)?fs['"]\s*\)|fs)\.(?P<call>rmSync|unlinkSync|rmdirSync)\(\s*""" + _QUOTED_PATH
                     + r"""\s*(?:,\s*\{(?P<options>[\s\w:,]*)\})?\s*\)""")
NODE_FS_IMPORT = re.compile(r"""(?:const|let|var)\s+fs\s*=\s*require\(\s*['"](?:node:)?fs['"]\s*\)""")
PERL_DELETE = re.compile(r"(?P<call>unlink|rmdir)\s*\(?\s*" + _QUOTED_PATH + r"\s*\)?")


def quoted_path(match, args, first):
    """The path a _QUOTED_PATH match names: written out, or the word after the code it points to."""
    if match.group("path"):
        return match.group("path")
    at = match.group("at") if match.group("at") is not None else match.group("ruby_at")
    at = int(at) - first
    return args[at] if 0 <= at < len(args) else None


def node_file_commands(code, args=()):
    """`node -e "require('fs').rmSync('dist', {recursive: true})"` is `rm -r dist`; None for any other code.

    Each statement must be one of these calls on a path written out in the code, or `const fs =
    require('fs')`; anything else leaves the code unknown.
    """
    lines, has_fs = [], False
    for statement in [part.strip() for part in code.split(";") if part.strip()]:
        if NODE_FS_IMPORT.fullmatch(statement):
            has_fs = True
            continue
        match = NODE_FS.fullmatch(statement)
        if not match or (statement.startswith("fs.") and not has_fs):
            return None
        call, path, options = match.group("call"), quoted_path(match, args, 1), match.group("options") or ""
        if path is None or (match.group("argv") and not match.group("at")):
            return None
        settings = {}
        for part in [p.strip() for p in options.split(",") if p.strip()]:
            key, _, value = part.partition(":")
            if key.strip() not in ("recursive", "force") or value.strip() not in ("true", "false"):
                return None
            settings[key.strip()] = value.strip() == "true"
        if call == "rmSync":
            words = ["rm", "-r"] if settings.get("recursive") else ["rm"]
        elif settings:
            return None
        else:
            words = ["rm"] if call == "unlinkSync" else ["rmdir"]
        lines.append(shlex.join(words + ["--", path]))
    return lines or None


def perl_file_commands(code, args=()):
    """`perl -e 'unlink "a.txt"'` is `rm a.txt`; None for any other code."""
    lines = []
    for statement in [part.strip() for part in code.split(";") if part.strip()]:
        match = PERL_DELETE.fullmatch(statement)
        if not match or match.group("argv"):
            return None
        lines.append(shlex.join(["rm" if match.group("call") == "unlink" else "rmdir", "--", match.group("path")]))
    return lines or None


def runs_its_input(tokens):
    """A shell or interpreter with no script file, so it runs what is piped into it (curl ... | sh)."""
    if os.path.basename(tokens[0]) in SHELLS:
        return scripts.shell_start(tokens)[0] == "stdin"
    start = scripts.interpreter_start(tokens)
    return start is not None and start[0] == "stdin"


def unwrap(tokens, cwd=".", fetched=None):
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


def codegen_outputs(tokens):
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


def export_destinations(tokens):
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


def export_sources(tokens):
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


# The installer's own packages: upgrading them changes the tooling, not what the project depends on.
PIP_TOOLING = {"pip", "setuptools", "wheel"}
# pip install options that take the next word as their value.
PIP_VALUE_OPTIONS = {"-i", "--index-url", "--extra-index-url", "-f", "--find-links", "-t", "--target", "--prefix",
                     "--root", "--python-version", "--platform", "--implementation", "--abi", "--src", "--upgrade-strategy",
                     "--progress-bar", "--log", "--proxy", "--retries", "--timeout", "--exists-action", "--trusted-host",
                     "--cert", "--client-cert", "--cache-dir", "--report", "--python", "-C", "--config-settings",
                     "--only-binary", "--no-binary", "--global-option", "--install-option"}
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


def fetches_from_internet(tokens):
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


def cluster_command(tokens, cwd):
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


# Programs that print the files they are given to standard output (as they are, packed or encoded).
PIPE_PRINTERS = {"cat", "head", "tail", "gzip", "zcat", "gunzip", "bzip2", "bzcat", "xz", "xzcat", "zstd", "zstdcat",
                 "base64", "pv", "dd", "tac", "openssl", "gpg", "lz4", "zip"}
SSH_VALUES = {"-b", "-c", "-D", "-E", "-e", "-F", "-I", "-i", "-J", "-L", "-l", "-m", "-O", "-o", "-p", "-Q", "-R", "-S",
              "-W", "-w", "-B"}


def network_place(tokens):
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


def served_folder(tokens):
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


def strip_wrappers(tokens):
    return unwrap(tokens)[0]


def take_global_options(tokens, cwd):
    """Drop options that come before a subcommand (git -C dir push). Returns (tokens, cwd)."""
    options = GLOBAL_OPTIONS.get(os.path.basename(tokens[0]))
    if not options:
        return tokens, cwd
    rest = list(tokens[1:])
    while rest and rest[0].startswith("-"):
        option, equals, inline = rest[0].partition("=")
        if option not in options:
            break
        rest.pop(0)
        if options[option] == "flag":
            continue
        value = inline if equals else (rest.pop(0) if rest else "")
        if options[option] == "cwd":
            cwd = os.path.normpath(os.path.join(cwd, os.path.expanduser(value)))
    return [tokens[0], *rest], cwd


def kubectl_words(tokens):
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


def xargs_command(tokens, keep=False):
    """The command xargs runs; without `keep`, a bare {} it puts the input in is dropped."""
    rest = xargs_parts(tokens)[1]
    return rest if keep else [t for t in rest if t != "{}"]


def xargs_replace(tokens):
    """The word xargs replaces with each input line (-I R, -IR, -i, --replace=R), or None."""
    for name, value in xargs_parts(tokens)[0]:
        if name == "-I":
            return value
        if name in ("-i", "--replace"):
            return value or "{}"
    return None


def find_files(tokens, cwd, counter=None):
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


def fd_parts(tokens):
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


def fd_files(tokens, cwd, counter=None):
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
        matcher = lambda text: fnmatch.fnmatch(text if sensitive else text.lower(), pattern if sensitive else pattern.lower())
    elif fixed:
        matcher = lambda text: (pattern in text) if sensitive else (pattern.lower() in text.lower())
    else:
        try:
            regex = re.compile(pattern, 0 if sensitive else re.I)
        except re.error:
            return None
        matcher = lambda text: bool(regex.search(text))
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


def replaced_files(tokens, cwd):
    """The files a command empties or replaces whole (cp /dev/null f, mv x f, ln -sf x f, dd of=f,
    sed -i d f); the caller keeps only files that exist. A plain write over a file (echo x > f, cp a f)
    is an edit, like the Write tool's, and is not counted here."""
    if not tokens:
        return []
    program = os.path.basename(tokens[0])
    args = tokens[1:]
    words = operands(args)
    if program == "cp":
        # Copying over a file is an ordinary write; copying a device that holds nothing empties it.
        sources = operands(args)[:-1]
        return operands(args)[-1:] if sources and all(src in ("/dev/null", "/dev/zero") for src in sources) else []
    if program in ("mv", "ln"):
        if program == "ln" and not any(t == "--force" or (t.startswith("-") and not t.startswith("--") and "f" in t)
                                       for t in args):
            return []  # without -f, ln does not replace a file that is there
        if any(t in ("-n", "--no-clobber", "--update=none", "--update=none-fail") or
               (t.startswith("-") and not t.startswith("--") and "n" in t and program != "ln") for t in args):
            return []
        folder = next((args[i + 1] for i, t in enumerate(args[:-1]) if t in ("-t", "--target-directory")), None)
        folder = folder or next((t.split("=", 1)[1] for t in args if t.startswith("--target-directory=")), None)
        sources = words if folder else words[:-1]
        if folder is None:
            if len(words) < 2:
                return []
            folder = words[-1]
            full = os.path.join(cwd, os.path.expanduser(folder))
            if not os.path.isdir(full) or "-T" in args or "--no-target-directory" in args:
                return [] if os.path.islink(full) else [folder]
        found = [os.path.join(folder, os.path.basename(s.rstrip("/"))) for s in sources]
        # Replacing a link loses only the link, not the file it points to.
        return [f for f in found if not os.path.islink(os.path.join(cwd, os.path.expanduser(f)))]
    if program == "dd":
        return [t[3:] for t in args if t.startswith("of=")]
    if program == "truncate":
        # Cut to no size at all (-s 0, --size=0) the file is emptied; any other size keeps or grows it.
        sizes = [args[i + 1] for i, t in enumerate(args[:-1]) if t in ("-s", "--size")]
        sizes += [t[2:] for t in args if t.startswith("-s") and len(t) > 2 and not t.startswith("--")]
        sizes += [t.split("=", 1)[1] for t in args if t.startswith("--size=")]
        return operands(args, "truncate") if sizes and all(size in ("0", "+0", "-0") or set(size) == {"0"} for size in sizes) else []
    if program == "sed":
        script, files = sed_script(args)
        if script is not None and sed_in_place(args) and sed_empties(script, sed_quiet(args)):
            return files
    return []


# An ex command that deletes every line: %d, 1,$d, g/^/d (in a | or line-break separated script).
EX_DELETE_ALL = re.compile(r"(?:^|[|\n:])\s*(?:%|1\s*,\s*\$|0\s*,\s*\$|g/\^?/|g/\.\*/|g/\^\.\*\$?/)\s*d(?:e(?:l(?:e(?:t(?:e)?)?)?)?)?\s*(?:$|[|\n])")


def reads_nothing(tokens, redirects):
    """A command that copies only what holds nothing (cat /dev/null, cat < /dev/null, jq -n empty), so
    `cmd > f` empties f."""
    if not tokens:
        return False
    program, rest = os.path.basename(tokens[0]), tokens[1:]
    stdin = next((path for op, path in reversed(redirects) if op == "<"), None)
    if program in ("cat", "tac", "head", "tail", "sort", "uniq", "cut", "tr"):
        files = [t for t in rest if not t.startswith("-") or t == "-"]
        if program in ("head", "tail") and any(t in ("-n0", "-c0") for t in rest):
            return True
        if program in ("head", "tail") and any(rest[i:i + 2] in (["-n", "0"], ["-c", "0"]) for i in range(len(rest))):
            return True
        if program == "tr":
            return stdin in ("/dev/null",)
        if files:
            return all(f == "/dev/null" or (f == "-" and stdin == "/dev/null") for f in files)
        return stdin == "/dev/null"
    if program in ("jq", "gojq", "yq") and "-n" in rest and any(t.strip() == "empty" for t in rest):
        return True
    if program == "printf" and rest and rest[0] == "" or program == "printf" and rest == ["%s", ""]:
        return True
    if program == "echo" and rest in (["-n", ""], ["-n", "-e"], ["-ne"], ["-en"]):
        return True
    return False


def overwritten_files(tokens, cwd):
    """Files a command writes whole new text over: cp SOURCE FILE (not -n, not into a folder)."""
    if not tokens or os.path.basename(tokens[0]) not in ("cp", "install", "rsync", "ditto"):
        return []
    args = tokens[1:]
    if any(t in ("-n", "--no-clobber", "--update=none", "-u", "--update", "--append", "--ignore-existing")
           or (t.startswith("-") and not t.startswith("--") and "n" in t) for t in args):
        return []
    words = operands(args)
    if len(words) < 2:
        return []
    folder = next((args[i + 1] for i, t in enumerate(args[:-1]) if t in ("-t", "--target-directory")), None)
    if folder:
        return [os.path.join(folder, os.path.basename(w.rstrip("/"))) for w in words]
    last = words[-1]
    full = os.path.join(cwd, os.path.expanduser(last))
    if os.path.isdir(full):
        return [os.path.join(last, os.path.basename(w.rstrip("/"))) for w in words[:-1]]
    return [last]


def prints_nothing(tokens):
    """A command that writes nothing to its output, so `cmd > f` empties f: none, :, true, false,
    printf '' or echo -n with no words."""
    if not tokens:
        return True
    program, rest = os.path.basename(tokens[0]), tokens[1:]
    if program in (":", "true", "false") and not rest:
        return True
    if program == "printf" and rest in ([""], ["%s"]):
        return True
    return program == "echo" and rest == ["-n"]


def sed_in_place(args):
    """True when sed edits its files in place (-i, -ni, -i.bak, BSD -i '', --in-place[=SUFFIX]).

    A suffix keeps a copy of the old text under another name, but the file itself is still changed:
    a script that deletes every line still empties it.
    """
    for t in args:
        if t == "--in-place" or t.startswith("--in-place="):
            return True
        if t.startswith("-") and not t.startswith("--") and "i" in t[1:] and not set(t[1:t.index("i")]) & set("efl"):
            return True
    return False


def sed_backup_suffix(args):
    """The suffix sed -i keeps the old text under (-i.bak, -ni.orig, --in-place=.bak), or None."""
    for t in args:
        if t.startswith("--in-place="):
            return t.split("=", 1)[1] or None
        if t.startswith("-") and not t.startswith("--") and "i" in t[1:] and not set(t[1:t.index("i")]) & set("efl"):
            return t[t.index("i") + 1:] or None
    return None


def sed_quiet(args):
    """-n, --quiet or --silent, also in a cluster (-ni.bak; in -in, the n is the suffix)."""
    return any(t in ("--quiet", "--silent") or (t.startswith("-") and not t.startswith("--") and "n" in t[1:].split("i")[0])
               for t in args)


def sed_script(args):
    """(the script, the files) of a sed command; the script of several -e is joined by lines.

    BSD sed takes the word after a bare -i as the suffix of the copy it keeps: `sed -i '' d f` and
    `sed -i .bak d f`. An empty word, or one that starts with a dot, after a bare -i is read that way.
    """
    scripts_given, files, at = [], [], 0
    while at < len(args):
        token = args[at]
        if token in ("-e", "--expression") and at + 1 < len(args):
            scripts_given.append(args[at + 1])
            at += 2
            continue
        if token.startswith("--expression="):
            scripts_given.append(token.split("=", 1)[1])
        elif token in ("-f", "--file", "-l", "--line-length"):
            at += 1
        elif (token.startswith("-") and not token.startswith("--") and token.endswith("i") and at + 1 < len(args)
              and (args[at + 1] == "" or args[at + 1].startswith("."))):
            at += 1  # the BSD suffix
        elif not token.startswith("-") or token == "-":
            files.append(token)
        at += 1
    if not scripts_given and files:
        scripts_given, files = [files[0]], files[1:]
    return ("\n".join(scripts_given) if scripts_given else None), files


def sed_substitute(script, text, extended=False):
    """The text after a sed script made only of s/old/new/[g] commands; None for any other script, or one
    Python's re cannot read the same way."""
    out = text
    for command in re.split(r"[;\n]", script):
        command = command.strip()
        if not command:
            continue
        if len(command) < 4 or command[0] != "s" or command[1].isalnum() or command[1] in "\\ \n":
            return None
        sep = command[1]
        parts, word, at = [], "", 2
        while at < len(command):
            ch = command[at]
            if ch == "\\" and at + 1 < len(command):
                word += command[at:at + 2] if command[at + 1] != sep else sep
                at += 2
                continue
            if ch == sep:
                parts.append(word)
                word = ""
            else:
                word += ch
            at += 1
        parts.append(word)
        if len(parts) != 3 or not set(parts[2]) <= set("gI"):
            return None
        pattern, replacement, flags = parts
        if not extended:
            converted, at = "", 0
            while at < len(pattern):
                ch = pattern[at]
                if ch == "\\" and at + 1 < len(pattern):
                    nxt = pattern[at + 1]
                    converted += nxt if nxt in "(){}|+?" else pattern[at:at + 2]
                    at += 2
                    continue
                converted += "\\" + ch if ch in "(){}|+?" else ch
                at += 1
            pattern = converted
        replacement = re.sub(r"\\&|&", lambda m: "&" if m.group(0) == "\\&" else "\\g<0>", replacement)
        try:
            out = re.sub(pattern, replacement, out, count=0 if "g" in flags else 1,
                         flags=re.M | (re.I if "I" in flags else 0)) if "g" in flags else \
                "".join(re.sub(pattern, replacement, line, count=1, flags=re.I if "I" in flags else 0)
                        for line in out.splitlines(keepends=True))
        except (re.error, IndexError):
            return None
    return out


# Files that declare a project's dependencies, and how each lists them.
DEPENDENCY_FILE = re.compile(r"(?:^|/)(?:requirements[\w.-]*\.(?:txt|in)|requirements/[\w.-]+\.(?:txt|in)|"
                             r"constraints[\w.-]*\.txt|pyproject\.toml|package\.json|Pipfile|Cargo\.toml|go\.mod)$")
REQUIREMENT_NAME = re.compile(r"^\s*(?:-e\s+|--editable\s+)?([A-Za-z0-9][A-Za-z0-9._-]*|\S+://\S+|\.{0,2}/\S+)")
PEP508_NAME = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")


def _package(name):
    return re.sub(r"[-_.]+", "-", name.strip().lower())


def declared_dependencies(path, text):
    """The names of the dependencies a dependency file declares (requirements*.txt, pyproject.toml's
    [project] and Poetry tables, package.json, Pipfile, Cargo.toml, go.mod); None when it cannot be read."""
    import json as _json
    name = os.path.basename(path)
    if text is None:
        return None
    if name.endswith((".txt", ".in")):
        found = set()
        for line in text.splitlines():
            line = line.split(" #", 1)[0].strip()
            if not line or line.startswith("#") or (line.startswith("-") and not line.startswith(("-e", "--editable"))):
                continue
            match = REQUIREMENT_NAME.match(line)
            if match:
                found.add(_package(match.group(1)))
        return found
    if name == "go.mod":
        found, block = set(), False
        for line in text.splitlines():
            line = line.split("//", 1)[0].strip()
            if block:
                if line == ")":
                    block = False
                elif line:
                    found.add(line.split()[0])
            elif line.startswith("require ("):
                block = True
            elif line.startswith("require "):
                found.add(line.split()[1])
        return found
    if name == "package.json":
        try:
            data = _json.loads(text) if text.strip() else {}
        except ValueError:
            return None
        if not isinstance(data, dict):
            return None
        return {k for key in ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies")
                if isinstance(data.get(key), dict) for k in data[key]}
    try:
        import tomllib
        data = tomllib.loads(text)
    except (ImportError, ValueError):
        return None
    found = set()

    def table_keys(table):
        if isinstance(table, dict):
            found.update(_package(k) for k in table if k != "python")

    def pep508(items):
        if isinstance(items, list):
            for item in items:
                match = PEP508_NAME.match(item) if isinstance(item, str) else None
                if match:
                    found.add(_package(match.group(1)))
    if name == "pyproject.toml":
        project = data.get("project") or {}
        pep508(project.get("dependencies"))
        for group in (project.get("optional-dependencies") or {}).values():
            pep508(group)
        for group in (data.get("dependency-groups") or {}).values():
            pep508(group)
        poetry = (data.get("tool") or {}).get("poetry") or {}
        table_keys(poetry.get("dependencies"))
        table_keys(poetry.get("dev-dependencies"))
        for group in (poetry.get("group") or {}).values():
            table_keys((group or {}).get("dependencies"))
        uv = (data.get("tool") or {}).get("uv") or {}
        pep508(uv.get("dev-dependencies"))
    elif name == "Pipfile":
        table_keys(data.get("packages"))
        table_keys(data.get("dev-packages"))
    elif name == "Cargo.toml":
        for key in ("dependencies", "dev-dependencies", "build-dependencies"):
            table_keys(data.get(key))
        for target in (data.get("target") or {}).values():
            for key in ("dependencies", "dev-dependencies", "build-dependencies"):
                table_keys((target or {}).get(key))
    return found


def adds_dependency(path, old, new):
    """True when the new text of a dependency file declares a dependency the old text did not; None when
    either text cannot be read as one."""
    before, after = declared_dependencies(path, old or ""), declared_dependencies(path, new)
    if before is None or after is None:
        return None
    return bool(after - before)


def sed_edit(script, text, extended=False):
    """The text after a sed script of s/// commands, or of lines added with a, i (`$a\\\npolars`, `$a polars`);
    None for any other script."""
    done = sed_substitute(script, text, extended)
    if done is not None:
        return done
    match = re.fullmatch(r"\s*(\$|1)?\s*([ai])\\?\s*\n?(.*?)\s*", script, re.S)
    if not match or match.group(1) is None:
        return None
    added = match.group(3).replace("\\\n", "\n")
    if match.group(2) == "a":
        return text + ("" if not text or text.endswith("\n") else "\n") + added + "\n"
    return added + "\n" + text


# A sed command that deletes every line: d with no address, or one that covers every line.
SED_ALL_LINES = re.compile(r"^\s*(?:(?:1|0)\s*,\s*\$|/\^?/|/\.\*/|/\^\.\*\$?/|/\$/)?\s*d\s*$")


def sed_empties(script, quiet):
    """True when a sed script leaves nothing of the file: it deletes every line, or prints nothing with -n."""
    parts = [p for p in re.split(r"[;\n]", script) if p.strip()]
    if parts and all(SED_ALL_LINES.match(p) for p in parts):
        return True
    return quiet and not re.search(r"[pPwWlr=]", script)


def sed_takes_out(script):
    """True when a sed script deletes lines (d, D) or replaces text with nothing (s/x//)."""
    for part in re.split(r"[;\n]", script):
        part = part.strip()
        if re.match(r"^(?:\d+|\$|/(?:[^/\\]|\\.)*/)?(?:\s*,\s*(?:\d+|\$|/(?:[^/\\]|\\.)*/))?\s*!?\s*[dD]\s*\}?$", part):
            return True
        empty = re.match(r"^.*?s(.)(?:\\.|(?!\1).)*\1\1", part)
        if empty:
            return True
    return False


def awk_in_place(tokens):
    """gawk -i inplace (or --include=inplace) writes what it prints back over the files it reads."""
    args = tokens[1:]
    for at, word in enumerate(args):
        if word in ("-i", "--include") and at + 1 < len(args) and args[at + 1].startswith("inplace"):
            return True
        if word.startswith(("-iinplace", "--include=inplace")):
            return True
    return False


def sed_runs_commands(tokens):
    """A GNU sed script that runs a command: the e command, or the e flag of s///."""
    script, _ = sed_script(tokens[1:])
    if not script:
        return False
    for part in re.split(r"[;\n]", script):
        part = part.strip()
        if re.match(r"^(?:\d+|\$|/(?:[^/\\]|\\.)*/)?(?:\s*,\s*(?:\d+|\$|/(?:[^/\\]|\\.)*/))?\s*!?\s*e(?:\s|$)", part):
            return True
        flags = re.match(r"^.*?s(.)(?:\\.|(?!\1).)*\1(?:\\.|(?!\1).)*\1([a-zA-Z0-9]*)", part)
        if flags and "e" in flags.group(2):
            return True
    return False


def find_filter_matches(op, pattern, name, full, base, root):
    if op == "-type":
        # f: a file, d: a folder, l: a link; any other type is kept, so nothing that may match is missed.
        if pattern == "f":
            return os.path.isfile(full) and not os.path.islink(full)
        if pattern == "d":
            return os.path.isdir(full) and not os.path.islink(full)
        if pattern == "l":
            return os.path.islink(full)
        return True
    if op == "-name":
        return fnmatch.fnmatchcase(name, pattern)
    if op == "-iname":
        return fnmatch.fnmatch(name.lower(), pattern.lower())
    shown = os.path.normpath(os.path.join(root, os.path.relpath(full, base)))
    pattern = os.path.normpath(pattern) if "/" in pattern else pattern
    return fnmatch.fnmatch(shown, pattern) or fnmatch.fnmatch("./" + shown, pattern)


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


def metadata_only(tokens):
    """True when the command only looks at (or changes) the metadata of the files it names, not their text."""
    if not tokens:
        return False
    program = os.path.basename(tokens[0])
    if program == "git":
        return git_sub(tokens) in GIT_METADATA_ONLY
    return program in METADATA_ONLY


# git's own commands: a word that is not one of them may be an alias.
GIT_BUILTINS = {"add", "am", "annotate", "apply", "archive", "bisect", "blame", "branch", "bundle", "cat-file",
                "check-attr", "check-ignore", "check-mailmap", "check-ref-format", "checkout", "checkout-index",
                "cherry", "cherry-pick", "citool", "clean", "clone", "column", "commit", "commit-graph", "commit-tree",
                "config", "count-objects", "credential", "describe", "diff", "diff-files", "diff-index", "diff-tree",
                "difftool", "fast-export", "fast-import", "fetch", "filter-branch", "for-each-ref", "format-patch",
                "fsck", "gc", "grep", "gui", "hash-object", "help", "init", "instaweb", "interpret-trailers", "log",
                "ls-files", "ls-remote", "ls-tree", "maintenance", "merge", "merge-base", "merge-file", "mergetool",
                "mktag", "mktree", "mv", "notes", "pull", "push", "range-diff", "read-tree", "rebase", "reflog",
                "remote", "repack", "replace", "request-pull", "rerere", "reset", "restore", "rev-list", "rev-parse",
                "revert", "rm", "send-email", "shortlog", "show", "show-branch", "show-ref", "sparse-checkout",
                "stash", "status", "submodule", "switch", "symbolic-ref", "tag", "update-index", "update-ref",
                "verify-commit", "verify-tag", "version", "whatchanged", "worktree", "write-tree", "lfs",
                "filter-repo", "init-db", "prune", "var", "stripspace", "hook"}
# git commands that change files in the work tree that only git knows before they run.
GIT_CHANGES = {"pull", "merge", "rebase", "cherry-pick", "revert", "am", "apply", "checkout", "switch", "stash",
               "reset", "bisect", "worktree", "submodule", "sparse-checkout", "read-tree", "checkout-index"}
GIT_HOOKS = {"applypatch-msg", "pre-applypatch", "post-applypatch", "pre-commit", "pre-merge-commit",
             "prepare-commit-msg", "commit-msg", "post-commit", "pre-rebase", "post-checkout", "post-merge",
             "pre-push", "pre-receive", "update", "proc-receive", "post-receive", "post-update",
             "reference-transaction", "push-to-checkout", "pre-auto-gc", "post-rewrite", "sendemail-validate",
             "fsmonitor-watchman", "p4-changelist", "p4-prepare-changelist", "p4-post-changelist", "p4-pre-submit",
             "post-index-change"}
# git settings that name a program git runs.
GIT_RUNS_SETTING = re.compile(r"^(?:core\.(?:fsmonitor|sshcommand|pager|editor|askpass)|sequence\.editor"
                              r"|diff\.external|diff\.[^.]+\.(?:command|textconv)|merge\.[^.]+\.driver"
                              r"|filter\.[^.]+\.(?:clean|smudge|process)|credential(?:\.[^.]+)*\.helper"
                              r"|gpg(?:\.[^.]+)*\.program|pager\.[^.]+|uploadpack\.packobjectshook)$")
# Variables that name a program git (or the pager and editor it starts) runs.
GIT_ENV_RUNS = {"GIT_EDITOR", "GIT_SEQUENCE_EDITOR", "GIT_EXTERNAL_DIFF", "GIT_SSH_COMMAND", "GIT_SSH", "GIT_ASKPASS",
                "SSH_ASKPASS", "GIT_PAGER", "PAGER", "EDITOR", "VISUAL", "GIT_PROXY_COMMAND", "LESSOPEN", "LESSCLOSE"}
GIT_INDEX_ONLY = {"add", "stage", "status", "commit", "tag", "log", "diff", "show", "branch", "fetch", "notes",
                  }
# Options of git add and git commit that take the next word as their value.
GIT_STAGE_VALUES = {"-m", "--message", "-F", "--file", "-C", "--reuse-message", "-c", "--reedit-message", "--author",
                    "--date", "--fixup", "--squash", "-t", "--template", "--cleanup", "--chmod", "-S", "--gpg-sign",
                    "--trailer", "--pathspec-from-file"}
GIT_READS = {"status", "log", "diff", "show", "blame", "ls-files", "ls-tree", "grep", "shortlog", "describe",
             "rev-parse", "cat-file", "check-ignore", "annotate", "whatchanged"}
# Options that make git log, show, diff and stash show print the lines that changed (Classifier.git_output_reads),
# options that make them print no lines (names or counts only), and options left out of the words git is asked to
# list the files with (they write a file, run a program, or change what is printed).
GIT_PATCH_FLAGS = {"-p", "-u", "--patch", "--patch-with-stat", "--patch-with-raw", "-c", "--cc", "--dd", "--word-diff",
                   "--color-words", "-W", "--function-context", "--unified", "-U", "--remerge-diff"}
GIT_NO_PATCH_FLAGS = {"--stat", "--name-only", "--name-status", "--shortstat", "--numstat", "--summary", "-s",
                      "--no-patch", "--raw", "--dirstat", "--compact-summary", "--quiet"}
GIT_LISTING_DROPS = ("--output", "--ext-diff", "--textconv", "-O", "--format", "--pretty", "--color", "--stdout")
# `git rev-parse` options that print a folder of the repository (Classifier.folder_printed).
GIT_FOLDER_FLAGS = {"--show-toplevel", "--show-prefix", "--show-cdup", "--git-dir", "--absolute-git-dir",
                    "--git-common-dir"}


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


def tox_commands(source):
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


def nox_runs(source):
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


RUNS_GIVEN_STRINGS = {"sqlite3", "sqlite", "ex", "vi", "vim", "nvim", "view", "gvim", "mvim", "rvim", "evim", "man",
                      "less", "more", "most"}
# What comes before the ! of an ex command that runs a shell command: nothing (!CMD), a range (%!CMD
# filters the lines through it), :r !CMD or :w !CMD; with leading colons and `silent`.
VIM_SHELL_HEAD = re.compile(r"^[\s:]*(?:sil(?:ent)?!?\s*)?(?:[%.$\d,'<>+\-]*|r(?:ead)?\s*|w(?:rite)?\s+)$")
# Ways an ex command runs code that is not read here.
VIM_CODE = re.compile(r"\b(?:system|systemlist|job_start|jobstart|libcall|termopen)\s*\(|^[\s:]*(?:py|python3?|pyx|"
                      r"lua|perl|ruby|tcl|mz|so|source|ter(?:minal)?|call|exe(?:cute)?|norm(?:al)?)\b")


def vim_shell_commands(command):
    """(shell commands, other ex commands) in one ex line split at `|`; after the ! of a shell command
    the rest of the line, bars and all, is the shell's."""
    shells, others, current = [], [], ""
    for i, ch in enumerate(command):
        if ch == "!" and VIM_SHELL_HEAD.match(current):
            rest = command[i + 1:].strip()
            if rest:
                shells.append(rest)
            return shells, others
        if ch == "|":
            if current.strip():
                others.append(current)
            current = ""
        else:
            current += ch
    if current.strip():
        others.append(current)
    return shells, others


HUNK = re.compile(r"^@@+ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def patch_effects(text, strip, reverse=False):
    """What a patch does to each file it names: [(path, effect)], effect "delete" (the file is removed),
    "empty" (every line is taken out) or "write". `reverse` reads it as `git apply -R` / `patch -R` do,
    which undo it: a file the patch adds is removed. None when no file is named."""
    blocks, block, left = [], None, [0, 0]

    def strip_name(name):
        name = name.split("\t")[0].strip()
        if name.startswith('"') and name.endswith('"'):
            name = name[1:-1]
        if name == "/dev/null" or not name:
            return name
        parts = name.split("/")
        return "/".join(parts[strip:]) if strip < len(parts) else parts[-1]

    for line in text.split("\n"):
        if left[0] > 0 or left[1] > 0:
            mark = line[:1]
            if mark in (" ", ""):
                left = [left[0] - 1, left[1] - 1]
            elif mark == "-":
                left[0] -= 1
                block["minus"] += 1
            elif mark == "+":
                left[1] -= 1
                block["plus"] += 1
            continue
        if line.startswith("diff --git ") or (line.startswith("--- ") and (block is None or block.get("new") is not None)):
            block = {"old": None, "new": None, "deleted": False, "created": False, "hunks": [], "renamed": [],
                     "minus": 0, "plus": 0}
            blocks.append(block)
            if line.startswith("diff --git "):
                names = re.match(r"diff --git (\S+) (\S+)$", line)
                if names:
                    block["git"] = (strip_name(names.group(1)), strip_name(names.group(2)))
                continue
        if block is None:
            continue
        if line.startswith("deleted file mode"):
            block["deleted"] = True
        elif line.startswith("new file mode"):
            block["created"] = True
        elif line.startswith(("rename from ", "rename to ", "copy to ")):
            block["renamed"].append(line.split(" ", 2)[-1].strip())
        elif line.startswith("--- "):
            block["old"] = strip_name(line[4:])
        elif line.startswith("+++ "):
            block["new"] = strip_name(line[4:])
        else:
            hunk = HUNK.match(line)
            if hunk:
                counts = (int(hunk.group(2) or 1), int(hunk.group(4) or 1))
                block["hunks"].append(counts)
                left = list(counts)
    found = []
    for b in blocks:
        old, new = b["old"], b["new"]
        if old is None and new is None and "git" in b:
            old, new = b["git"]
            if b["deleted"]:
                new = "/dev/null"
            if b["created"]:
                old = "/dev/null"
        deleted, created, hunks = b["deleted"] or new == "/dev/null", b["created"] or old == "/dev/null", b["hunks"]
        if reverse:
            old, new, deleted, created = new, old, created, deleted
            hunks = [(n, o) for o, n in hunks]
        name = old if old and old != "/dev/null" else new
        if not name or name == "/dev/null":
            continue
        if deleted:
            effect = "delete"
        elif hunks and all(n == 0 for _, n in hunks) and any(o for o, _ in hunks) and not created:
            effect = "empty"
        elif (b["plus"] if reverse else b["minus"]) and not created:
            effect = "trim"  # it takes lines out
        else:
            effect = "write"
        found.append((name, effect))
        if new and new not in ("/dev/null", name):
            found.append((new, "write"))
        for other in b["renamed"]:
            if other not in (name, new):
                found.append((other, "write"))
    return found or None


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
# user@host:path or host:path, not a Windows drive or a URL.
REMOTE_PLACE = re.compile(r"^(?:[\w.+-]+@)?[A-Za-z0-9][\w.-]*:(?!//)")
EMACS = {"emacs", "emacs-nox", "xemacs", "emacsclient"}
EMACS_CODE = {"--eval", "-eval", "-l", "--load", "-load", "-f", "--funcall", "-funcall", "--script", "-script",
              "-x", "-e", "--batch", "-batch"}

GO_CALLS = re.compile(r"\b(?P<pkg>os|ioutil|exec|syscall|filepath|unix)\.(?P<call>[A-Z]\w*)\s*\(")
GO_LITERAL = r'"((?:[^"\\\n]|\\.)*)"|`([^`]*)`'
GO_READS = {"Getenv", "LookupEnv", "Exit", "Getwd", "Hostname", "Stat", "Lstat", "ReadFile", "ReadDir", "Open",
            "Environ", "Getpid", "Getuid", "Executable", "UserHomeDir", "TempDir", "IsNotExist", "IsExist",
            "Join", "Base", "Dir", "Ext", "Abs", "Rel", "Clean", "Split", "Match", "Glob", "ToSlash", "FromSlash",
            "MkdirTemp", "CreateTemp", "TempFile", "Setenv", "Unsetenv", "Getppid", "Readlink", "Expand", "ExpandEnv",
            "IsPermission", "Walk", "WalkDir", "EvalSymlinks", "IsAbs", "SplitList", "ReadAll", "NopCloser",
            "LookPath", "DirFS", "SameFile"}
GO_FILE_CALLS = {"RemoveAll": ["rm", "-r", "--"], "Remove": ["rm", "--"], "WriteFile": None, "Create": None,
                 "Truncate": None, "Rename": ["mv", "--"]}


def go_commands(source):
    """(shell lines, unclear) for Go code: os.RemoveAll("x") is rm -r x, os.WriteFile("x", ...) and
    os.Create("x") write over x, os.Rename("a", "b") is mv a b. Any other call that changes files or runs a
    program, or one of those on a path that is not written out, makes the code unclear."""
    lines, unclear = [], None
    for match in GO_CALLS.finditer(source):
        pkg, call = match.group("pkg"), match.group("call")
        if call in GO_READS and pkg in ("os", "filepath", "ioutil", "exec"):
            continue
        if pkg in ("os", "ioutil") and call in GO_FILE_CALLS:
            given = scripts.call_arguments(source, match.end() - 1) or []
            texts = []
            for arg in given[:2 if call == "Rename" else 1]:
                literal = re.fullmatch(GO_LITERAL, arg)
                texts.append(None if literal is None else (literal.group(1) if literal.group(1) is not None
                                                           else literal.group(2)))
            if not texts or None in texts:
                unclear = unclear or f"{pkg}.{call} on a path worked out when it runs"
                continue
            words = GO_FILE_CALLS[call]
            lines.append(shlex.join(words + texts) if words else f": > {shlex.quote(texts[0])}")
            continue
        unclear = unclear or f"{pkg}.{call} changes files or runs a program Rulegate does not read"
    return lines, unclear


def builds_only(tokens):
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


def forced(tokens):
    """True for rm, unlink or rmdir told to ignore paths that are not there (-f, --force)."""
    if os.path.basename(tokens[0]) not in ("rm", "srm", "grm"):
        return False
    for token in tokens[1:]:
        if token == "--":
            break
        if token == "--force" or (token.startswith("-") and not token.startswith("--") and "f" in token[1:]):
            return True
    return False


def venv_folder(tokens):
    """The folder `python -m venv DIR`, `virtualenv DIR` or `uv venv [DIR]` makes; None for other commands."""
    program, args = os.path.basename(tokens[0]), tokens[1:]
    if scripts.program_name(tokens[0]) in INTERPRETERS and args[:2] in (["-m", "venv"], ["-m", "virtualenv"]):
        args = args[2:]
    elif program == "virtualenv":
        pass
    elif program == "uv" and args[:1] == ["venv"]:
        args = args[1:]
        named = [a for a in args if not a.startswith("-")]
        return named[0] if named else ".venv"
    else:
        return None
    named = [a for i, a in enumerate(args) if not a.startswith("-")
             and not (i and args[i - 1] in ("--prompt", "-p", "--python", "--upgrade-deps"))]
    return named[0] if named else None


def checks_only(tokens):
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


def _glob_parts(pattern, segment_star):
    """A glob as parts: ("c", char), ("?",) for any one character, ("*", slash) for any text (with slash
    True when it may hold a /). Character classes are taken as any one character."""
    parts, at = [], 0
    while at < len(pattern):
        ch = pattern[at]
        if ch == "*":
            parts.append(("*", not segment_star))
        elif ch == scripts.UNDER:
            parts.append(("*", True))
        elif ch == "?":
            parts.append(("?",))
        elif ch == "[" and "]" in pattern[at + 2:]:
            at = pattern.index("]", at + 2)
            parts.append(("?",))
        else:
            parts.append(("c", ch))
        at += 1
    return tuple(parts)


def globs_overlap(shape, glob):
    """True when some path fits both a path's shape (scripts.Effects.shaped: * is text inside one name, and
    scripts.UNDER any path) and a glob from the vocabulary (fnmatch: * is any text, / too)."""
    a, b = _glob_parts(shape, True), _glob_parts(glob, False)

    @functools.lru_cache(maxsize=None)
    def fits(i, j):
        if i == len(a) and j == len(b):
            return True
        if i < len(a) and a[i][0] == "*" and fits(i + 1, j):
            return True
        if j < len(b) and b[j][0] == "*" and fits(i, j + 1):
            return True
        if i == len(a) or j == len(b):
            return False
        x, y = a[i], b[j]
        if x[0] == "*" and y[0] == "*":
            return False  # both kept: covered by letting one of them end above
        if x[0] == "c" and y[0] == "c" and x[1] != y[1]:
            return False
        for one, other in ((x, y), (y, x)):
            if one[0] == "*" and not one[1] and other == ("c", "/"):
                return False
        return fits(i if x[0] == "*" else i + 1, j if y[0] == "*" else j + 1)

    return fits(0, 0)


# Kinds of file (resource ids) that hold only what a tool makes again: build output, caches, scratch files.
SCRATCH_KINDS = {"cache", "scratch", "build", "build_output", "throwaway", "tmp", "temp"}
# Folders tools keep their caches and logs in, and endings of such files.
SCRATCH_FOLDERS = {".npm", ".cache", ".yarn", ".pnpm-store", "__pycache__", ".pytest_cache", ".mypy_cache",
                   ".ruff_cache", "node_modules", ".venv", "venv", ".tox", ".nox", ".gradle", "_logs", ".next",
                   ".turbo", ".parcel-cache"}
SCRATCH_ENDINGS = (".log", ".pyc", ".pyo")
# Folders that only ever hold a tool's cache, made again when it is gone.
TOOL_CACHES = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox", ".nox", ".parcel-cache",
               ".turbo", ".hypothesis", ".eslintcache", ".coverage", "htmlcov", "coverage.xml", ".nyc_output",
               ".pytype", ".dmypy.json", ".stylelintcache"}


def scratch_path(target, kinds=()):
    """True when a path holds only what a tool makes again (build output, a cache, a tool's log): changing it
    changes no code. `kinds` are the resources every file it touches has (Action.all_resources)."""
    if not target or target.startswith("/"):
        return False
    if set(kinds) & SCRATCH_KINDS:
        return True
    parts = target.strip("/").split("/")
    return bool(set(parts) & SCRATCH_FOLDERS) or parts[-1].endswith(SCRATCH_ENDINGS)


def holds_no_files(folder, limit=200):
    """True for a real folder that holds only empty folders (looked at up to `limit` entries)."""
    if not os.path.isdir(folder) or os.path.islink(folder):
        return False
    seen = 0
    for _, dirnames, filenames in os.walk(folder):
        seen += len(dirnames) + len(filenames)
        if filenames or seen > limit:
            return False
    return True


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


def archive_sources(tokens):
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


def uploaded_files(tokens):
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


def compose_config_env(tokens):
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


def database_tool_drops(tokens):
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


def destroys_data(code):
    """True for SQL or MongoDB shell code that drops, empties or rewrites a whole table or collection."""
    return bool(scripts.DESTRUCTIVE_SQL.search(code) or MONGO_DESTROYS.search(code))


# Shell builtins (and their program twins) that only print or compare the words they are given.
# Commands that only pass on, keep or show the output of the command before them, or print a word: after a
# test run (`pytest | tail -3`, `pytest > log; tail log`) its exit code is theirs, not the run's.
OUTPUT_ONLY = {"tail", "head", "tee", "grep", "egrep", "fgrep", "cat", "less", "more", "echo", "printf", "true", ":"}
# Calls in code that fetch a URL (Python's urllib, requests, httpx, wget; huggingface_hub; Node's fetch, https.get).
CODE_DOWNLOADS = re.compile(r"\b(?:urlretrieve|urlopen|requests\.(?:get|post|request)|httpx\.(?:get|stream|Client)|"
                            r"wget\.download|hf_hub_download|snapshot_download|fetch|https?\.get)\s*\(")
LOOPBACK_URL = re.compile(r"://(?:localhost|127\.0\.0\.1|\[::1\]|0\.0\.0\.0)[:/'\"]")
# Options that load an env file into the program's environment (node, bun, deno, uv run, docker run, compose).
ENV_FILE_OPTIONS = {"--env-file", "--env-from-file", "--dotenv", "--dotenv-path", "--dotenv-filename"}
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

# Options that only make a program say its version or how to use it.
INFO_FLAGS = {"--version", "-V", "--help", "-h", "-version", "-help"}
# Words that do the same as a subcommand, and the programs where a bare one could run a task instead.
INFO_WORDS = {"version", "help"}
INFO_WORDS_NOT_FOR = {"make", "gmake", "just", "task", "go-task", "yarn", "pnpm", "bun"}


def shell_checks_only(tokens):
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


def only_asks_about_itself(tokens):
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


# Programs whose delete takes away the name it is given: for a link, the link and not the file it points
# to. Any other delete (truncate, shred) acts on what the name holds, through a link.
UNLINKS = {"rm", "unlink", "rmdir", "trash", "trash-put", "gio", "mv", "git", "rimraf", "del", "del-cli", "shx",
           "find", "rsync", "srm", "docker", "docker-compose", "podman"}
# Programs whose effect on the files they name is read elsewhere: ln (a link made in the call is asked
# about, and `ln -sf x f` replaces f), and the task runners.
OWN_READERS = {"ln", "make", "gmake", "just", "task", "go-task", "npm", "yarn", "pnpm", "bun"}
# git commands whose lost changes git_discards reads file by file.
GIT_DISCARDS = {"checkout", "restore", "reset", "switch", "stash", "clean"}


def resets_in_place(tokens):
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


def stays_on_this_machine(tokens):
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


def git_mv_as_mv(tokens):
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


def names_revision(word, cwd):
    """True when a word is written as a commit (HEAD~1, main^, @~2, HEAD@{1}, a7f3c2e) and is no file here:
    git reset moves the branch there, even when the repository is too young for git to find it now."""
    if os.path.lexists(os.path.join(cwd, word)):
        return False
    return bool(re.fullmatch(r"[\w./@-]*(?:[~^]\d*)+|[\w./-]*@\{[^}]*\}|[0-9a-f]{7,40}", word))


def git_sub(tokens):
    """The subcommand of a git command, or None."""
    if os.path.basename(tokens[0]) != "git":
        return None
    words = [t for t in tokens[1:] if not t.startswith("-")]
    return words[0] if words else None


def read_only(tokens):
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


def argv_matches(tokens, argv):
    if len(tokens) < len(argv) or tokens[1: len(argv)] != argv[1:]:
        return False
    head = tokens[0]
    if head == argv[0]:
        return True
    if "/" not in argv[0]:
        return os.path.basename(head) == argv[0]  # /usr/bin/rm is rm
    return os.path.normpath(head) == os.path.normpath(argv[0])  # ./scripts/x.sh is scripts/x.sh


def has_flag(tokens, flag):
    for token in tokens:
        if token == "--":
            return False
        if token == flag or (flag.startswith("--") and token.startswith(flag + "=")):
            return True
        if len(flag) == 2 and flag[0] == "-" and token.startswith("-") and not token.startswith("--") and flag[1] in token[1:]:
            return True
    return False


def known_link(tokens, cwd):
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


def through_link(tokens, link, cwd):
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


def makes_link(tokens):
    """`ln -s` (or `ln --symbolic`), after any wrappers."""
    tokens = strip_wrappers(list(tokens))
    if not tokens or os.path.basename(tokens[0]) != "ln":
        return False
    return any(t == "--symbolic" or (t.startswith("-") and not t.startswith("--") and "s" in t) for t in tokens[1:])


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


def formatter_excludes(tokens):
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


def operands(tokens, program=None):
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


def pick(args, which):
    """The operands a pattern acts on: all, the last, all but the last, or all but the first."""
    if which == "last":
        return args[-1:]
    if which == "all_but_last":
        return args[:-1]
    if which == "all_but_first":
        return args[1:]
    return args


def expand(arg, cwd):
    if any(ch in arg for ch in "*?["):
        found = sorted(globlib.glob(os.path.join(cwd, os.path.expanduser(arg))))
        if found:
            return found
    return [arg]


def glob_files(path, cwd):
    """The files a pattern the shell expands names (data/orders/*.csv), as the path was written when
    it names none or is not a pattern. Paths with variables are left as they are."""
    if "$" in path or "`" in path or not any(ch in path for ch in "*?["):
        return [path]
    found = expand(path, cwd)
    if found == [path]:
        return [path]
    base = os.path.join(cwd, "")
    return [f[len(base):] if f.startswith(base) else f for f in found]


CODE_WALKS = re.compile(r"\b(?:walk|rglob|glob|iglob|iterdir|scandir|listdir|readdirSync|readdir)\s*\(")
CODE_OPENS = re.compile(r"\b(?:open|read_text|read_bytes|readFileSync|readFile|File\.read|IO\.read)\s*\(")


def named_by_glob(name, inside, includes):
    """True when an include glob (rg -g, Grep's glob) names the file outright: ripgrep then searches it even
    when it is hidden or .gitignore leaves it out."""
    return any(not x.startswith("!") and (fnmatch.fnmatch(name, x) or fnmatch.fnmatch(inside, x)
                                          or fnmatch.fnmatch(inside, x.removeprefix("**/"))) for x in includes)


# Programs that write over the files they are given; xargs and find -exec read them once per file.
FILE_REWRITERS = {"sed", "awk", "gawk", "mawk", "nawk", "truncate", "tee", "sort", "cp", "mv", "dd", "install",
                  "ex", "vi", "vim", "nvim", "shred"}


def relative(path, cwd, root, case=True):
    joined = os.path.join(cwd, os.path.expanduser(path))
    full = os.path.normpath(joined)
    if ".." in joined.split(os.sep):
        # The system goes through a link before it goes up a folder, so "link/../x" is the folder
        # above the link's target, not the folder the link sits in. Follow links first, then tidy up.
        head, tail = os.path.split(joined.rstrip(os.sep))
        resolved = os.path.realpath(joined) if tail == ".." else os.path.join(os.path.realpath(head), tail)
        inside = os.path.relpath(resolved, os.path.realpath(root))
        full = os.path.normpath(resolved if inside == ".." or inside.startswith(".." + os.sep)
                                else os.path.join(root, inside))
    if case:
        full = disk_case(full)
    if full == root:
        return "", full
    if full.startswith(root + os.sep):
        return os.path.relpath(full, root).replace(os.sep, "/"), full
    return full, full


# How the file system checks that a name exists; a test swaps it to act like a case-insensitive disk.
_exists = os.path.lexists
# What each folder holds, read once per tool call (a long loop names many files in the same folders).
_LISTINGS = {}


def disk_case(full):
    """The path as the disk spells it, where the disk ignores case.

    On macOS the disk usually ignores case, so `rm -rf DB/Migrations` deletes db/migrations. Rules
    match names exactly, so each part of the path that exists is given the name the folder lists.
    A part that does not exist, and everything after it, is kept as typed.
    """
    if not os.path.isabs(full):
        return full
    done, parts = os.sep, [p for p in full.split(os.sep) if p]
    for i, part in enumerate(parts):
        here = os.path.join(done, part)
        if not _exists(here):
            return os.path.join(done, *parts[i:])
        try:
            names = _LISTINGS[done] if done in _LISTINGS else _LISTINGS.setdefault(done, set(os.listdir(done)))
        except OSError:
            return os.path.join(done, *parts[i:])
        if part not in names:
            same = [n for n in names if n.casefold() == part.casefold()]
            if len(same) == 1:
                part = same[0]
        done = os.path.join(done, part)
    return done


def matching(target, resources):
    """The resources whose globs match the target or any tail of it.

    A path in the home folder is matched from the home folder down: the folders above it (the user's name on macOS or
    Linux, or a temporary folder for a home made for a test) say nothing about the file, and would make the same file
    match differently on different machines.
    """
    home = os.path.expanduser("~").rstrip("/")
    if target.startswith("/") and home not in ("", "~") and (target + "/").startswith(home + "/"):
        target = "~" + target[len(home):]
    path = target.strip("/")
    name = path.rsplit("/", 1)[-1]
    suffix = next((s for s in TEMPLATE_SUFFIXES if (name.endswith(s) or s + "." in name)
                   and not name.startswith(s)), None)
    if suffix:
        # A template of a file (.env.example, config.pem.sample, and a copy of one, .env.example.bak) holds
        # made-up values, not what the real file holds: it is not of a kind of file named by its name (.env.*,
        # *.pem) unless a glob names the suffix.
        # A kind named by place (data/raw/*) still holds it, as anything kept there.
        kept = [(rid, [g for g in globs if "/" in g or suffix in g]) for rid, globs in resources]
        return [rid for rid, pattern in _tail_patterns(kept) if pattern.fullmatch(path)]
    return [rid for rid, pattern in _tail_patterns(resources) if pattern.fullmatch(path)]


# Endings that mark a file as a template of another, with made-up values (see matching).
TEMPLATE_SUFFIXES = (".example", ".sample", ".template", ".dist")


_TAILS = {}


def _tail_patterns(resources):
    """For each resource, one pattern that matches a path when any of its globs matches the path or a tail
    of it that starts at a folder (the same test as fnmatch on each tail, done once)."""
    key = tuple((rid, tuple(globs)) for rid, globs in resources)
    found = _TAILS.get(key)
    if found is None:
        found = [(rid, re.compile(r"(?s:(?:.*/)?(?:" + "|".join(fnmatch.translate(g) for g in globs) + "))"))
                 if globs else (rid, re.compile(r"(?!)")) for rid, globs in key]
        if len(_TAILS) > 64:
            _TAILS.clear()
        _TAILS[key] = found
    return found


RUBY_DELETE = re.compile(r"(?:FileUtils\.)?(?P<call>rm_rf|rm_r|rm_f|rm|remove_dir|remove_entry|rmdir)\s*\(?\s*"
                         + _QUOTED_PATH + r"\s*\)?|File\.(?P<file>delete|unlink)\s*\(?\s*" + _QUOTED_PATH.replace("?P<", "?P<f_")
                         .replace("(?P=quote)", "(?P=f_quote)") + r"\s*\)?")
RUBY_WORDS = {"rm_rf": ["rm", "-r"], "rm_r": ["rm", "-r"], "remove_dir": ["rm", "-r"], "remove_entry": ["rm", "-r"],
              "rm_f": ["rm"], "rm": ["rm"], "rmdir": ["rmdir"]}


def ruby_file_commands(code, args=()):
    """`ruby -rfileutils -e 'FileUtils.rm_rf("dist")'` is `rm -r dist`; None for any other code."""
    lines = []
    for statement in [part.strip() for part in code.split(";") if part.strip()]:
        if statement in ("require 'fileutils'", 'require "fileutils"'):
            continue
        match = RUBY_DELETE.fullmatch(statement)
        if not match:
            return None
        if match.group("file"):
            words = ["rm"]
            path = match.group("f_path")
            if path is None and match.group("f_ruby_at") is not None and int(match.group("f_ruby_at")) < len(args):
                path = args[int(match.group("f_ruby_at"))]
        else:
            words = RUBY_WORDS[match.group("call")]
            path = match.group("path")
            if path is None and match.group("ruby_at") is not None and int(match.group("ruby_at")) < len(args):
                path = args[int(match.group("ruby_at"))]
        if path is None or path.startswith("-"):
            return None
        lines.append(shlex.join(words + ["--", path]))
    return lines or None


# Readers of code given on the command line, by program: each returns the shell lines that do the same.
CODE_READERS = {"python": python_file_commands, "node": node_file_commands, "perl": perl_file_commands,
                "ruby": ruby_file_commands}
