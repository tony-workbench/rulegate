"""Paths: how a path is written from the repository root, which globs and kinds it matches, and what is on disk."""

from __future__ import annotations

import fnmatch
import functools
import glob as globlib
import os
import re

from .. import scripts
from .programs import INTERPRETERS

WALK_LIMIT = 5000
LISTED_FILES = 200  # files a listing (find, ls, git ls-files) given to a delete is read for at most


def venv_folder(tokens: list[str]) -> str | None:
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


def globs_overlap(shape: str, glob: str) -> bool:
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


def scratch_path(target: str, kinds: list[str] = ()) -> bool:
    """True when a path holds only what a tool makes again (build output, a cache, a tool's log): changing it
    changes no code. `kinds` are the resources every file it touches has (Action.all_resources)."""
    if not target or target.startswith("/"):
        return False
    if set(kinds) & SCRATCH_KINDS:
        return True
    parts = target.strip("/").split("/")
    return bool(set(parts) & SCRATCH_FOLDERS) or parts[-1].endswith(SCRATCH_ENDINGS)


def holds_no_files(folder: str, limit: int = 200) -> bool:
    """True for a real folder that holds only empty folders (looked at up to `limit` entries)."""
    if not os.path.isdir(folder) or os.path.islink(folder):
        return False
    seen = 0
    for _, dirnames, filenames in os.walk(folder):
        seen += len(dirnames) + len(filenames)
        if filenames or seen > limit:
            return False
    return True


def pick(args: list[str], which: str) -> list[str]:
    """The operands a pattern acts on: all, the last, all but the last, or all but the first."""
    if which == "last":
        return args[-1:]
    if which == "all_but_last":
        return args[:-1]
    if which == "all_but_first":
        return args[1:]
    return args


def expand(arg: str, cwd: str) -> list[str]:
    if any(ch in arg for ch in "*?["):
        found = sorted(globlib.glob(os.path.join(cwd, os.path.expanduser(arg))))
        if found:
            return found
    return [arg]


def glob_files(path: str, cwd: str) -> list[str]:
    """The files a pattern the shell expands names (data/orders/*.csv), as the path was written when
    it names none or is not a pattern. Paths with variables are left as they are."""
    if "$" in path or "`" in path or not any(ch in path for ch in "*?["):
        return [path]
    found = expand(path, cwd)
    if found == [path]:
        return [path]
    base = os.path.join(cwd, "")
    return [f[len(base):] if f.startswith(base) else f for f in found]


def named_by_glob(name: str, inside: str, includes: list[str]) -> bool:
    """True when an include glob (rg -g, Grep's glob) names the file outright: ripgrep then searches it even
    when it is hidden or .gitignore leaves it out."""
    return any(not x.startswith("!") and (fnmatch.fnmatch(name, x) or fnmatch.fnmatch(inside, x)
                                          or fnmatch.fnmatch(inside, x.removeprefix("**/"))) for x in includes)


def relative(path: str, cwd: str, root: str, case: bool = True) -> tuple[str, str]:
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


def disk_case(full: str) -> str:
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


def matching(target: str, resources: list[tuple[str, list]]) -> list[str]:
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
