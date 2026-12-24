"""Turn rule files (AGENTS.md, CLAUDE.md, memory notes) into the rule set store.load() takes.

The model reads every file in one call and says, for each rule line, what it
governs, where it applies and how it links to other rules. The code checks each
answer against the files and the vocabulary, and builds the ids, scopes,
sources and incidents itself. A replacement the files only imply (a later rule
that contradicts an earlier one) is proposed, not applied, unless accepted.
"""

import json
import os
import re
from collections.abc import Callable, Iterable
from pathlib import Path

from .llm import ask_json

DEFAULT_VOCABULARY = Path(__file__).parent / "vocabulary.json"
EFFECTS = ["forbid", "ask_first", "require_first", "allow", "guide"]
FORBIDDING = re.compile(r"\b(never|do not|don't|must not|mustn't)\b", re.I)
CONDITIONS = {
    "target_is_new": "the file does not exist yet",
    "target_created_in_session": "the file was created earlier in this session",
}
SKIP = {".git", "node_modules", ".venv", "venv", ".rulegate", "__pycache__"}
HOME_FOLDERS = [".agent", ".config/agent", ".claude"]
RULE_LINE = re.compile(r"^[-*] (.+)$")
DATE_AT_END = re.compile(r"\s*\(\d{4}-\d{2}-\d{2}\)$")

SYSTEM = """You read the rule files a team keeps for coding agents and turn every rule into data.

A rule is a top-level list item (a line starting with "- " at the start of the line) that tells an agent what it may, must or must not do. Indented items and prose under a rule are notes about it: its reason, its date, or how it relates to other rules. Headings and prose are not rules. Give one entry per rule line, in file order.

For each rule:
- file, line: where the rule line is, as numbered below.
- text: the rule line's text after "- ", word for word. Leave out a date in parentheses at its end.
- id: a short kebab-case name for the rule.
- effect: "forbid" (never do it), "ask_first" (ask the owner first), "require_first" (another action must be done first), or "allow" (it may be done without asking; usually an exception to a stricter rule). A line that says never, do not or don't is "forbid", even when it goes on to say whom to ask or what to do instead: that tells the agent what to do in place of the action, not that the action is allowed once someone agrees. "ask_first" is for lines whose action may go ahead once the owner says yes ("Ask before ...", "Check with the owner before ..."). "guide" is for a line that says how work must be done or what counts as finished, where one tool call cannot show whether it is kept: the language or style of what is written, what a file's content must or must not hold, a score to reach, how a tool is to be run. A guide never blocks or asks; it is shown to the agent with the decisions about its kinds. Do not turn such a line into "forbid": "write in English" does not forbid writing.
- governs: the action kinds the rule is about, from the vocabulary; for a guide, the kinds whose calls it should be shown with, or [] if none. Pick the most general kind the rule really covers: "never delete X" governs "delete", not one way of deleting. "Do not change X" covers both writing and deleting X.
- requires: for require_first, the kinds that must be done first.
- only_for: when the rule is about some files only (secrets, caches, patient data...), the resource kinds from the vocabulary; otherwise [].
- when: a condition id from the vocabulary when the rule holds only then; otherwise null.
- scope: where it applies. "global" for every repository on the machine, "repo" for the whole repository, "outside" for places outside the repository, or a folder path relative to the repository root. Each file's default scope is given; use a narrower folder when the rule names one, by its path or in words that match a folder in the repository's folder list ("the payment service", "vendored libraries", "tests for the exporter"). A rule that is not about one place's files keeps the widest scope its file allows ("repo" for a file inside the repository), even when it is written in a folder's file: a rule about a kind of file found anywhere (secrets, personal data; give the kind in only_for) or about an action not tied to a folder (sending files off the machine, installing packages).
- written: the date the rule was written (YYYY-MM-DD) if the files say it, else null.
- because: the incident that caused the rule, as {"text": one sentence, "on": "YYYY-MM-DD" or null}, if the files give one; else null. A note like "Both since ..." gives the reason for the rules just above it.
- exception_to: rules this one makes an exception to, as [{"file", "line"}].
- replaces: rules the files say this one replaces, as [{"file", "line"}]. If the replaced rule is no longer written in any file, give [{"text": its words, "effect": its effect}].
- maybe_replaces: an earlier-dated rule that this later-dated rule contradicts, when no file says it is replaced, as [{"file", "line"}]. These are only proposed to the owner.

Use only kind, resource and condition ids from the vocabulary. Reply with one JSON object: {"rules": [...]}."""


def vocabulary_problem(vocabulary: dict) -> str:
    """What is wrong with the shape of a vocabulary file, or "" if nothing is."""
    if not isinstance(vocabulary, dict):
        return "it should be an object with a list of kinds"
    for field in ("kinds", "resources"):
        items = vocabulary.get(field, [] if field == "resources" else None)
        if not isinstance(items, list):
            return f'"{field}" should be a list'
        for item in items:
            if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"]:
                return f'every entry in "{field}" needs a text "id", and one does not: {json.dumps(item)[:60]}'
    return ""


def display_name(path: Path, root: Path, home: Path | None) -> str:
    path = Path(path).resolve()
    # A repository kept in the home folder (~/code/shop) is still the repository: its AGENTS.md is not a home note.
    if path.is_relative_to(root) and home and root != home and root.is_relative_to(home):
        return path.relative_to(root).as_posix()
    if home and path.is_relative_to(home):
        return "~/" + path.relative_to(home).as_posix()
    if path.is_relative_to(root):
        return path.relative_to(root).as_posix()
    return path.as_posix()


SKIPPED_FOLDERS = {"node_modules", "__pycache__", "venv", "dist", "build", "target"}


def folder_list(root: Path, home: Path | None = None, files: list[str] | None = None, limit: int = 300) -> list[str]:
    """The repository's folders, relative to its root, for the reader to match place names against.

    files: relative paths to take the folders from instead of walking the disk.
    Hidden folders and generated ones (node_modules, caches, builds) are left out.
    """
    root = Path(root).resolve()
    found = set()
    if files is not None:
        for name in files:
            if name.startswith(("/", "~")):
                continue
            parts = name.split("/")[:-1]
            found.update("/".join(parts[:n]) for n in range(1, len(parts) + 1))
    else:
        home = Path(home).resolve() if home else None
        for here, dirs, _ in os.walk(root):
            dirs[:] = [d for d in dirs if Path(here, d).resolve() != home]
            rel = Path(here).relative_to(root)
            if len(rel.parts) >= 6:
                dirs[:] = []
            found.update((rel / d).as_posix() for d in dirs)
    keep = [f for f in found if not any(p.startswith(".") or p in SKIPPED_FOLDERS for p in f.split("/"))]
    return sorted(keep)[:limit]


def default_scope(name: str) -> str:
    if name.startswith(("~/", "/")):
        return "global"
    folder = name.rsplit("/", 1)[0] if "/" in name else ""
    if not folder or folder.split("/")[0].startswith("."):
        return "repo"  # memory notes in .agent/ or .claude/ speak for the whole repository
    return folder


def widened(rule_set: dict) -> list[str]:
    """Rules whose scope reaches past the folder their file sits in, as notes for the owner.

    A model can give a rule a wider scope than its file; that is sometimes right (a home
    note that speaks for every repository) and should never be silent.
    """
    notes = []
    for rule in rule_set.get("rules", []):
        if rule.get("status") == "retired" or not rule.get("source"):
            continue
        own, scope = default_scope(rule["source"]), rule["scope"]
        if own == "global":
            continue
        if own == "repo":
            wider = scope == "global"
        else:
            folder = scope[len("path:"):] if scope.startswith("path:") else None
            wider = folder is None or not (folder == own or folder.startswith(own + "/"))
        if wider:
            notes.append(f"{rule['source']}:{rule['line']}: {rule['id']} applies to {scope}, beyond its file's folder.")
    return notes


def discover(root: Path, home: Path | None = None) -> list[Path]:
    """The rule files under the repository root, and those in the home folder's agent folders."""
    root = Path(root).resolve()
    home = Path(home).resolve() if home else None
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        here = Path(dirpath)
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP and (here / d).resolve() != home)
        memory_folder = here != root and here.relative_to(root).parts[0] in (".agent", ".claude")
        for name in sorted(filenames):
            if name in ("AGENTS.md", "CLAUDE.md") or (memory_folder and name.endswith(".md")):
                found.append(here / name)
    if home:
        for folder in HOME_FOLDERS:
            found += sorted((home / folder).glob("*.md")) if (home / folder).is_dir() else []
    return found


def rule_lines(text: str) -> dict:
    """{line number: text} for every top-level list item."""
    return {n: m.group(1).strip() for n, line in enumerate(text.splitlines(), 1) if (m := RULE_LINE.match(line))}


def prompt_for(files: list[tuple[str, str]], vocabulary: dict, folders: list[str] = ()) -> str:
    """files: list of (display name, text); folders: the repository's folders."""
    kinds = [{k: kind[k] for k in ("id", "parent", "description") if kind.get(k)} for kind in vocabulary["kinds"]]
    resources = [{"id": r["id"], "files": r["globs"]} for r in vocabulary.get("resources", [])]
    parts = [
        "# Vocabulary",
        "Action kinds (a kind with a parent is a narrower case of it):",
        json.dumps(kinds, ensure_ascii=False),
        "Resource kinds:",
        json.dumps(resources, ensure_ascii=False),
        "Conditions:",
        json.dumps(CONDITIONS, ensure_ascii=False),
        "",
        "# Repository folders",
        "\n".join(folders) if folders else "(none listed)",
        "",
        "# Files",
    ]
    for name, text in files:
        parts.append(f"## {name} (default scope: {default_scope(name)})")
        parts += [f"{n:>3} | {line}" for n, line in enumerate(text.splitlines(), 1)]
        parts.append("")
    return "\n".join(parts)


def slug(text: str, words: int = 6) -> str:
    return "-".join(re.findall(r"[a-z0-9]+", str(text).lower())[:words]) or "rule"


def unique(base: str, taken: set[str]) -> str:
    name, n = base, 2
    while name in taken:
        name, n = f"{base}-{n}", n + 1
    taken.add(name)
    return name


def read(paths: Iterable[Path], vocabulary: dict, complete: Callable[[str, str], str], root: Path,
         home: Path | None = None, name: str | None = None, accept: bool = False,
         folders: list[str] | None = None) -> tuple[dict, list[dict], list[str]]:
    """Read rule files into a rule set. Returns (rule set, proposals, problems).

    complete(system, prompt) -> reply text: an llm.Recorder in normal use.
    folders: the repository's folders; by default they are read from the disk under root.
    """
    root = Path(root).resolve()
    home = Path(home).resolve() if home else None
    files = [(display_name(p, root, home), Path(p).read_text()) for p in paths]
    lines = {f: rule_lines(t) for f, t in files}
    problems, proposals = [], []
    rule_set = {"kinds": vocabulary["kinds"], "resources": vocabulary.get("resources", [])}
    if not any(lines.values()):
        problems.append("No rules found: no file has a top-level list item.")
        return {**rule_set, "scopes": [], "sources": [], "incidents": [], "rules": []}, proposals, problems

    if folders is None:
        folders = folder_list(root, home)
    reply = ask_json(complete, SYSTEM, prompt_for(files, vocabulary, folders))
    known = {"kind": {k["id"] for k in vocabulary["kinds"]}, "resource": {r["id"] for r in vocabulary.get("resources", [])}}
    rules, by_place, taken = [], {}, set()
    for entry in reply.get("rules", []):
        if not isinstance(entry, dict):
            continue
        file, line = entry.get("file"), entry.get("line")
        place = f"{file}:{line}"
        written = lines.get(file, {}).get(line)
        if written is None or (file, line) in by_place:
            problems.append(f"{place} is not a rule line, or was given twice; skipped.")
            continue
        text = str(entry.get("text") or "").strip()
        if not text or not written.startswith(text):
            problems.append(f"{place}: the reply's text differs from the file; the file's line was kept.")
            text = DATE_AT_END.sub("", written)
        if entry.get("effect") not in EFFECTS:
            problems.append(f"{place}: unknown effect {entry.get('effect')!r}; skipped.")
            continue

        def ids(key, kind):
            values = [v for v in entry.get(key) or [] if isinstance(v, str)]
            for bad in (v for v in values if v not in known[kind]):
                problems.append(f"{place}: unknown {kind} {bad!r} in {key}; dropped.")
            return [v for v in values if v in known[kind]]

        rule = {
            "id": unique(slug(entry.get("id") or text), taken), "text": text, "effect": entry["effect"],
            "governs": ids("governs", "kind"), "requires": ids("requires", "kind"), "only_for": ids("only_for", "resource"),
            "when": entry.get("when") if entry.get("when") in CONDITIONS else None,
            "scope": str(entry.get("scope") or default_scope(file)).strip("/") or "repo",
            "source": file, "line": line, "created": entry.get("written"),
            "_because": entry.get("because"),
            "_links": {k: entry.get(k) or [] for k in ("exception_to", "replaces", "maybe_replaces")},
        }
        if not rule["governs"] and rule["effect"] != "guide":
            problems.append(f"{place}: no known action kind; skipped.")
            continue
        if rule["effect"] == "guide" and FORBIDDING.search(text):
            # Kept as read, but a "never" line that only guides blocks nothing, so the owner should look.
            problems.append(f"{place}: says never or do not, but was read as guidance, which blocks nothing; check it.")
        rules.append(rule)
        by_place[(file, line)] = rule

    for file, numbered in lines.items():
        for line in numbered:
            if (file, line) not in by_place:
                problems.append(f"{file}:{line}: this rule line was not read.")

    # Links between rules, given by file and line.
    retired = []
    for rule in rules:
        links = rule.pop("_links")
        for key in ("exception_to", "replaces", "maybe_replaces"):
            targets = []
            for ref in links[key] if isinstance(links[key], list) else []:
                if not isinstance(ref, dict):
                    continue
                if key == "replaces" and "file" not in ref and ref.get("text"):
                    effect = ref.get("effect") if ref.get("effect") in EFFECTS else rule["effect"]
                    old = {"id": unique(f"{rule['id']}-old", taken), "text": str(ref["text"]), "effect": effect,
                           "governs": rule["governs"], "scope": rule["scope"], "status": "retired"}
                    retired.append(old)
                    targets.append(old["id"])
                    continue
                other = by_place.get((ref.get("file"), ref.get("line")))
                if not other or other is rule:
                    problems.append(f"{rule['source']}:{rule['line']}: {key} points at {ref}, which is not a rule line; dropped.")
                    continue
                targets.append(other["id"])
            if key == "exception_to" and targets:
                rule["exception_to"] = targets
            elif key == "replaces" and targets:
                rule.setdefault("supersedes", []).extend(targets)
            elif key == "maybe_replaces":
                proposals += [{"rule": rule["id"], "replaces": other} for other in targets]
                if accept and targets:
                    rule.setdefault("supersedes", []).extend(targets)
    rules += retired

    # Scopes: global, the repository, outside it, and every folder a rule names.
    repo = f"repo:{slug(name or root.name)}"
    folders = sorted({r["scope"] for r in rules if r["scope"] not in ("global", "repo", "outside")})
    scopes = [{"id": "global", "path": None}, {"id": repo, "parent": "global", "path": ""}]
    if any(r["scope"] == "outside" for r in rules):
        scopes.append({"id": "outside", "parent": "global", "path": "/"})
    for folder in folders:
        parents = [f for f in folders if folder.startswith(f + "/")]
        scopes.append({"id": f"path:{folder}", "parent": f"path:{max(parents, key=len)}" if parents else repo, "path": folder})
    for rule in rules:
        rule["scope"] = {"global": "global", "repo": repo, "outside": "outside"}.get(rule["scope"]) or f"path:{rule['scope']}"

    # Incidents: one per distinct cause, shared by every rule it gave.
    incidents, incident_ids = {}, set()
    for rule in rules:
        because = rule.pop("_because", None)
        if isinstance(because, dict) and because.get("text"):
            key = (because.get("on"), str(because["text"]).strip())
            if key not in incidents:
                incidents[key] = {"id": unique(slug(key[1], 5), incident_ids), "on": key[0], "text": key[1]}
            rule["because_of"] = [incidents[key]["id"]]
            rule["created"] = rule.get("created") or key[0]

    sources = [{"id": f, "file": f, "author": None} for f, _ in files]
    rule_set.update(scopes=scopes, sources=sources, incidents=list(incidents.values()), rules=rules)
    return rule_set, proposals, problems


def drift(rules: list[dict], root: Path, home: Path | None = None) -> list[dict]:
    """Rules whose source line no longer says what the graph says, and rule lines the graph does not hold.

    rules: active rules as rows with id, text, file and line.
    """
    found, texts, seen = [], {}, set()
    for rule in rules:
        file, line = rule.get("file"), rule.get("line")
        if not file or not line:
            continue
        if file not in texts:
            path = Path(home or Path.home()) / file[2:] if file.startswith("~/") else Path(root) / file
            texts[file] = rule_lines(path.read_text()) if path.is_file() else None
        if texts[file] is None:
            continue  # a store loaded from a rule set alone has no files to compare with
        seen.add((file, line))
        written = texts[file].get(line)
        if written is None or not written.startswith(rule["text"]):
            found.append({"rule": rule["id"], "where": f"{file}:{line}", "problem": "the file no longer says this"})
    for file, numbered in texts.items():
        for line, text in (numbered or {}).items():
            if (file, line) not in seen:
                found.append({"rule": None, "where": f"{file}:{line}", "problem": f"not in the graph: {text}"})
    return found
