"""Programs that change a file in place (sed, awk, ex, patches, dependency files) and what is left in it."""

from __future__ import annotations

import fnmatch
import os
import re

from .programs import operands


def replaced_files(tokens: list[str], cwd: str) -> list[str]:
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


def reads_nothing(tokens: list[str], redirects: list[tuple[str, str]]) -> bool:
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


def overwritten_files(tokens: list[str], cwd: str) -> list[str]:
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


def prints_nothing(tokens: list[str]) -> bool:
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


def sed_in_place(args: list[str]) -> bool:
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


def sed_backup_suffix(args: list[str]) -> str | None:
    """The suffix sed -i keeps the old text under (-i.bak, -ni.orig, --in-place=.bak), or None."""
    for t in args:
        if t.startswith("--in-place="):
            return t.split("=", 1)[1] or None
        if t.startswith("-") and not t.startswith("--") and "i" in t[1:] and not set(t[1:t.index("i")]) & set("efl"):
            return t[t.index("i") + 1:] or None
    return None


def sed_quiet(args: list[str]) -> bool:
    """-n, --quiet or --silent, also in a cluster (-ni.bak; in -in, the n is the suffix)."""
    return any(t in ("--quiet", "--silent") or (t.startswith("-") and not t.startswith("--") and "n" in t[1:].split("i")[0])
               for t in args)


def sed_script(args: list[str]) -> tuple[str | None, list[str]]:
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


def sed_substitute(script: str, text: str, extended: bool = False) -> str | None:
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


def declared_dependencies(path: str, text: str) -> set[str] | None:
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


def adds_dependency(path: str, old: str | None, new: str) -> bool | None:
    """True when the new text of a dependency file declares a dependency the old text did not; None when
    either text cannot be read as one."""
    before, after = declared_dependencies(path, old or ""), declared_dependencies(path, new)
    if before is None or after is None:
        return None
    return bool(after - before)


def sed_edit(script: str, text: str, extended: bool = False) -> str | None:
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


def sed_empties(script: str, quiet: bool) -> bool:
    """True when a sed script leaves nothing of the file: it deletes every line, or prints nothing with -n."""
    parts = [p for p in re.split(r"[;\n]", script) if p.strip()]
    if parts and all(SED_ALL_LINES.match(p) for p in parts):
        return True
    return quiet and not re.search(r"[pPwWlr=]", script)


def sed_takes_out(script: str) -> bool:
    """True when a sed script deletes lines (d, D) or replaces text with nothing (s/x//)."""
    for part in re.split(r"[;\n]", script):
        part = part.strip()
        if re.match(r"^(?:\d+|\$|/(?:[^/\\]|\\.)*/)?(?:\s*,\s*(?:\d+|\$|/(?:[^/\\]|\\.)*/))?\s*!?\s*[dD]\s*\}?$", part):
            return True
        empty = re.match(r"^.*?s(.)(?:\\.|(?!\1).)*\1\1", part)
        if empty:
            return True
    return False


def awk_in_place(tokens: list[str]) -> bool:
    """gawk -i inplace (or --include=inplace) writes what it prints back over the files it reads."""
    args = tokens[1:]
    for at, word in enumerate(args):
        if word in ("-i", "--include") and at + 1 < len(args) and args[at + 1].startswith("inplace"):
            return True
        if word.startswith(("-iinplace", "--include=inplace")):
            return True
    return False


def sed_runs_commands(tokens: list[str]) -> bool:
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


def find_filter_matches(op: str, pattern: str, name: str, full: str, base: str, root: str) -> bool:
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


HUNK = re.compile(r"^@@+ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def patch_effects(text: str, strip: int, reverse: bool = False) -> list[tuple[str, str]] | None:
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
