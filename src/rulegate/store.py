"""Open the rule graph and load rule data into it."""

from __future__ import annotations

import json
import os
import posixpath
import random
import shutil
import time
from pathlib import Path
from typing import TYPE_CHECKING

from . import queries
from .queries import Db

if TYPE_CHECKING:
    import relate

SCHEMA = queries.many("schema")

ORDER = ["kinds", "resources", "scopes", "sources", "incidents", "rules"]

# Statements per node or relationship type. Each takes $rows.
LOAD = {section: queries.many(f"load/{section}") for section in ORDER}


# Seconds to wait in all for another process to let go of the store. Hook calls the agent runs in
# parallel (eight Reads at once) each hold it for a moment; this stays well inside the hook's budget.
LOCK_WAIT = 6.0


def connect(path: Path | str, lock_wait: float = LOCK_WAIT) -> relate.Connection:
    """Open the graph at `path` (a directory store, or ':memory:') and make sure the schema exists.

    A writable store is open to one process at a time. When another one holds it, wait with short,
    growing, jittered pauses for up to `lock_wait` seconds before giving up.
    """
    if path != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    import relate  # imported here so the browser build, which brings its own store, can load this module

    deadline = time.monotonic() + lock_wait
    pause = 0.02
    while True:
        try:
            db = relate.connect(str(path))
            break
        except relate.OperationalError as error:
            left = deadline - time.monotonic()
            if "storage locked" not in str(error) or left <= 0:
                raise
            time.sleep(min(left, pause * random.uniform(0.5, 1.5)))
            pause = min(pause * 2, 0.25)
    for statement in SCHEMA:
        db.execute(statement)
    try:
        db.rulegate_file = path != ":memory:"  # a store on disk, which one process holds at a time
    except AttributeError:
        pass
    return db


def release(db: Db) -> None:
    """Close a store on disk at once, so another process waiting for it gets it; in-memory graphs stay open."""
    if getattr(db, "rulegate_file", False):
        try:
            db.close()
        except Exception:
            pass


def write_whole(path: Path, text: str) -> None:
    """Write a file in one step, so a run cut short leaves the old text or the new one, never half of it.

    A link is followed to its file, and the file keeps its permissions."""
    path = path.resolve()
    beside = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        beside.touch()
        if path.exists():
            shutil.copymode(path, beside)  # before the text goes in, which may hold a token
        beside.write_text(text)
        os.replace(beside, path)
    finally:
        beside.unlink(missing_ok=True)


def glob_pattern(glob: str) -> str:
    """A place pattern (gs://analytics/*, me@host:*) as the regular expression Cypher's =~ matches whole: * is
    any text, ? one character, everything else itself."""
    import re
    return "".join(".*" if ch == "*" else "." if ch == "?" else re.escape(ch) for ch in glob)


class RuleSetError(Exception):
    """A rule set file that is missing or not in the expected shape."""


EFFECTS = ("allow", "ask_first", "forbid", "guide", "require_first")
TARGETS = ("all", "last", "all_but_last", "all_but_first")


def _texts(value):
    """A non-empty list of non-empty strings."""
    return isinstance(value, list) and bool(value) and all(isinstance(v, str) and v for v in value)

# What each field of a rule, kind or scope points to: (section in the file, node label in the graph).
REFERENCES = {
    "rules": {"governs": ("kinds", "ActionKind"), "requires": ("kinds", "ActionKind"), "only_for": ("resources", "ResourceKind"),
              "because_of": ("incidents", "Incident"), "exception_to": ("rules", "Rule"), "supersedes": ("rules", "Rule"),
              "scope": ("scopes", "Scope"), "source": ("sources", "Source")},
    "kinds": {"parent": ("kinds", "ActionKind")},
    "scopes": {"parent": ("scopes", "Scope")},
}


def check(db: Db, data: dict, replace: bool = False) -> None:
    """Refuse a rule set whose rules would load but quietly decide nothing.

    A misspelt effect, or an id that names no kind, scope or incident, loads without
    an error and leaves the rule with no edge to walk, so a `forbid` stops nothing.
    """
    if not isinstance(data, dict):
        raise RuleSetError("a rule set is a JSON object with the lists kinds, resources, scopes, sources, incidents and rules")
    for section in ORDER:
        if not isinstance(data.get(section, []), list) or not all(isinstance(r, dict) for r in data.get(section, [])):
            raise RuleSetError(f'"{section}" must be a list of objects')
        seen = set()
        for row in data.get(section, []):
            if not isinstance(row.get("id"), str) or not row["id"]:
                raise RuleSetError(f'every entry in "{section}" needs an "id"')
            if row["id"] in seen:
                raise RuleSetError(f'"{section}" has the id "{row["id"]}" twice; the second would merge into the first')
            seen.add(row["id"])
    for resource in data.get("resources", []):
        if not _texts(resource.get("globs")):
            raise RuleSetError(f'resource "{resource["id"]}": globs must be a list of patterns, such as [".env"]')
    for scope in data.get("scopes", []):
        path = scope.get("path")
        if path is not None and path not in ("", "/") and (
                not isinstance(path, str) or path != posixpath.normpath(path) or path == "." or path.startswith("../")):
            raise RuleSetError(f'scope "{scope["id"]}": path {json.dumps(path)} matches no file; write it as a plain path '
                               'from the repository root, with no "./" and no "/" at the end, such as "db/migrations"')
    for kind in data.get("kinds", []):
        name = f'kind "{kind["id"]}"'
        if not isinstance(kind.get("tools", []), list) or not all(isinstance(t, str) for t in kind.get("tools", [])):
            raise RuleSetError(f"{name}: tools must be a list of tool names")
        commands = kind.get("commands", [])
        if not isinstance(commands, list):
            raise RuleSetError(f"{name}: commands must be a list")
        for pattern in commands:
            if not isinstance(pattern, dict) or not _texts(pattern.get("argv")):
                raise RuleSetError(f'{name}: every command needs "argv", a list of words such as ["git", "push"]')
            if pattern.get("targets", "all") not in TARGETS or pattern.get("no_args") not in (None, "cwd"):
                raise RuleSetError(f'{name}: targets must be one of {", ".join(TARGETS)}, and no_args only "cwd"')
            if pattern.get("operands") not in (None, "some"):
                raise RuleSetError(f'{name}: operands may only be "some" (the command must name something, as in npm install left-pad)')
            if not isinstance(pattern.get("into_folder", False), bool):
                raise RuleSetError(f"{name}: into_folder must be true or false")
            for key in ("flags_any", "flags_none"):
                if key in pattern and not _texts(pattern[key]):
                    raise RuleSetError(f"{name}: {key} must be a list of flags")
            if "files" in pattern and not _texts(pattern["files"]):
                raise RuleSetError(f'{name}: files must be a list of file name patterns, such as ["*.py"]')
    known = {}

    def ids(section, label):
        if section not in known:
            known[section] = {r["id"] for r in data.get(section, [])}
            if not (replace and section == "rules"):  # rules the new set replaces cannot be pointed to
                known[section] |= {row["id"] for row in db.execute(queries.get("ids"), {"label": label})}
        return known[section]

    for rule in data.get("rules", []):
        name = f'rule "{rule["id"]}"'
        if rule.get("effect") not in EFFECTS:
            raise RuleSetError(f'{name}: effect {json.dumps(rule.get("effect"))} is not one of {", ".join(EFFECTS)}')
        if not isinstance(rule.get("text"), str) or not rule["text"].strip():
            raise RuleSetError(f"{name} has no text")
        if not rule.get("governs") and rule["effect"] != "guide":
            raise RuleSetError(f"{name} governs no action kind, so it would never apply")
        if rule["effect"] == "require_first" and not rule.get("requires"):
            raise RuleSetError(f"{name} is require_first but requires nothing, so it would never ask for a first step")
        if not rule.get("scope"):
            raise RuleSetError(f"{name} has no scope")
        if rule.get("status", "active") not in ("active", "retired"):
            raise RuleSetError(f'{name}: status {json.dumps(rule.get("status"))} is not active or retired')
        if "only_to" in rule and not _texts(rule["only_to"]):
            raise RuleSetError(f'{name}: only_to must be a list of places, such as ["gs://analytics/*"]')
    for section, fields in REFERENCES.items():
        for row in data.get(section, []):
            for field, (target, label) in fields.items():
                value = row.get(field)
                if value is not None and not isinstance(value, str) and not (
                        isinstance(value, list) and all(isinstance(v, str) for v in value)):
                    raise RuleSetError(f'{section[:-1]} "{row["id"]}": {field} must be an id or a list of ids')
                for ref in ([value] if isinstance(value, str) else value or []):
                    if ref not in ids(target, label):
                        raise RuleSetError(f'{section[:-1]} "{row["id"]}": {field} names "{ref}", which is not in "{target}"')


def load(db: Db, data: dict, replace: bool = False) -> list:
    """Load a rule set (the structure of examples/orchard/graph.json) into the graph.

    With replace, rules already in the graph that the set does not have are removed, and
    their ids returned; the history of what was done in each session stays.
    """
    check(db, data, replace)
    removed = []
    if replace:
        keep = [rule["id"] for rule in data.get("rules", [])]
        removed = [row["id"] for row in db.execute(queries.get("init/rules_not_in"), {"keep": keep})]
        if removed:
            db.execute(queries.get("init/remove_rules"), {"ids": removed})
        # The links of what stays are written again from the file, so a link the file dropped
        # (an exception, a kind it governs) does not linger.
        ids = {section: [row["id"] for row in data.get(section, [])] for section in ("rules", "kinds", "scopes")}
        for statement in queries.many("init/clear_links"):
            db.execute(statement, ids)
    for section in ORDER:
        rows = [dict(row) for row in data.get(section, [])]
        if section == "kinds":
            for row in rows:
                row["commands_json"] = json.dumps(row.get("commands", []))
                row.setdefault("parent", None)
                row.setdefault("target", "cwd")
                for key in ("description", "changes", "creates", "removes", "copies"):
                    row.setdefault(key, None)
        if section == "rules":
            for row in rows:
                for key in ("when", "source", "line", "status"):
                    row.setdefault(key, None)
                # Each place the rule is kept to becomes a :Destination node with the pattern Cypher matches.
                row["destinations"] = [{"glob": g, "pattern": glob_pattern(g)} for g in row.get("only_to") or []]
        if section == "scopes":
            for row in rows:
                row.setdefault("parent", None)
                row.setdefault("path", None)
        if not rows:
            continue
        for statement in LOAD[section]:
            db.execute(statement, {"rows": rows})
    # A new rule can make an earlier action of a session a prerequisite: write its STALES edges.
    db.execute(queries.get("gate/stale"), {"session": None, "call": None})
    return removed


def load_file(db: Db, path: Path | str, replace: bool = False) -> list:
    try:
        text = Path(path).read_text()
    except OSError as error:
        raise RuleSetError(f"{path}: {error.strerror.lower() if error.strerror else error}") from None
    except UnicodeDecodeError as error:
        raise RuleSetError(f"{path} is not a text file ({error})") from None
    try:
        data = json.loads(text)
    except json.JSONDecodeError as error:
        raise RuleSetError(f"{path} is not valid JSON (line {error.lineno}, column {error.colno})") from None
    try:
        return load(db, data, replace)
    except RuleSetError as error:
        raise RuleSetError(f"{path}: {error}") from None
