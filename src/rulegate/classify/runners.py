"""Task runners (make, npm run, just, task) and containers (docker, podman): what they run, and where."""

from __future__ import annotations

import os
import re
import shlex
from typing import TYPE_CHECKING

from .. import search, taskfiles
from .actions import Action
from .programs import (
    COMPOSE_PROGRAMS, CONTAINER_PROGRAMS, MAKES, PACKAGE_RUNNERS, installed_node_program, take_global_options,
)

if TYPE_CHECKING:
    from ..taskfiles import Plan

# JavaScript tools `yarn NAME` and `pnpm NAME` run from node_modules/.bin when no script has that name.
NODE_TOOLS = {"prettier", "eslint", "biome", "tsc", "jest", "vitest", "mocha", "rimraf", "del-cli", "prisma", "knex",
              "sequelize", "typeorm", "drizzle-kit", "webpack", "vite", "rollup", "esbuild", "next", "nuxt", "stylelint"}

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
             "ignored-builds", "cat-file", "cat-index", "find-hash", "recursive", "-r", "install-test", "it"},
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

# How the options of docker, podman and compose are read: those that name another machine, those that take a value.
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
    "--health-startup-retries", "--health-startup-success", "--health-startup-timeout", "--pod-id-file",
    "--retry", "--retry-delay", "--shm-size-systemd", "--health-log-destination",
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


class TaskRunners:
    # --- task runners: make, npm run, just, task --------------------------------

    def runner(self, tokens: list[str], cwd: str, depth: int) -> bool:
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

    def vocabulary(self, tokens: list[str], cwd: str) -> None:
        """What the vocabulary itself says the command does (make test, npm test), if it lists it."""
        listed, listed_cwd = take_global_options(tokens, cwd)
        if self.match(listed):
            self.command(listed, listed_cwd)

    def target_says(self, tokens: list[str], names: list[str], why: str) -> None:
        """Ask about a target that cannot be read when its name says it does what a rule restricts
        (clean, distclean, wipe-data), as named_after_kind does for a program it does not know."""
        hits = self.words_say(names)
        if hits:
            self.add_unknown(" ".join(tokens), f"{why}, and the target's name says {' or '.join(hits)}; "
                             "ask before running it")

    def words_say(self, names: list[str]) -> list[str]:
        said = [w for name in names for w in re.split(r"[-_.=:/]+", name.lower()) if w]
        roots = {search.stem(word) for word, _ in search.widened(" ".join(said))}
        for word in said:
            # A name made of a verb and more (distclean, cleanall) says the verb too.
            for verb in SAID_INSIDE:
                if verb in word and verb != word:
                    roots |= {search.stem(w) for w, _ in search.widened(verb)}
        return sorted(kind for kind, verbs in self.verbs.items() if roots & verbs)

    def run_plan(self, tokens: list[str], plan: Plan, cwd: str, depth: int, what: str) -> None:
        for command in plan.parse:
            self.shell(command, cwd, depth + 1)
        if plan.script:
            self.shell(plan.script, cwd, depth + 1)
        if plan.unclear:
            self.add_unknown(" ".join(tokens), f"{what}: {plan.unclear}, so Rulegate cannot tell all it deletes or "
                             "runs; ask before running it")

    def make(self, tokens: list[str], cwd: str, depth: int) -> None:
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
                elif name in ("--question", "--touch", "--version", "--help"):
                    runs = False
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
        plan = taskfiles.make_plan("\n".join(texts), goals, lambda path: self.read_text(path, cwd) if
                                 self.file_here(path, cwd) else None, lambda path: self.file_here(path, cwd),
                                 overrides, cwd, dry, keep_going)
        self.run_plan(tokens, plan, cwd, depth, "make")
        self.vocabulary(tokens, cwd)

    def file_here(self, name: str, cwd: str) -> bool:
        full = os.path.normpath(os.path.join(cwd, os.path.expanduser(name)))
        return full in self.written or os.path.isfile(full)

    def package_script(self, tokens: list[str], cwd: str, depth: int) -> bool:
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
        plan = taskfiles.package_plan(text, name, args, around=program != "bun" or True)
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

    def unread_script(self, tokens: list[str], names: list[str], why: str, cwd: str) -> bool:
        self.target_says(tokens, names, why)
        self.vocabulary(tokens, cwd)
        return True

    def just(self, tokens: list[str], cwd: str, depth: int) -> None:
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
        self.run_plan(tokens, taskfiles.just_plan(text, words, overrides, dry), folder, depth, "just")

    # --- containers: docker and podman run a command with folders of this machine mounted -------------

    def container(self, tokens: list[str], cwd: str, depth: int) -> bool:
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

    def docker_volumes(self, program: str, compose: bool, rest: list[str], cwd: str, text: str) -> bool:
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

    def bind_mount(self, parts: list[str], cwd: str) -> tuple[str, str] | str | None:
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

    def in_container(self, path: str, mounts: list[tuple[str, str]], unmapped: str = "") -> str:
        """The path here for a path in the container: under a mount, the folder it is mounted from;
        anywhere else the container's own (CONTAINER_ONLY), or unknown when the mounts cannot be read."""
        if unmapped:
            return CONTAINER_UNKNOWN + path
        for target, host in sorted(mounts, key=lambda m: -len(m[0])):
            if path == target or path.startswith(target.rstrip("/") + "/"):
                return os.path.normpath(host + "/" + path[len(target):])
        return CONTAINER_ONLY + path

    def place_container_actions(self, start: int, text: str, why: str) -> None:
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
