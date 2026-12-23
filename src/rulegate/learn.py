"""Add a rule from a correction the owner gave, tied to the action that caused it.

The model drafts the rule from the correction, the action just taken and the
vocabulary. The code checks the draft, adds the Rule and an Incident that
points at that action, writes the rule as one line in the rule file for its
scope (so the files and the graph stay the same), and runs the health checks
for the new rule. A conflict is shown with three ways to settle it.
"""

import json
import subprocess
from collections.abc import Callable, Mapping
from datetime import date
from pathlib import Path
from typing import Any

from . import gate, health, queries, store
from .llm import ModelError, ask_json
from .reader import CONDITIONS, EFFECTS, slug, unique
from .queries import Db

LAST_ACTION = queries.get("learn/last_action")
VOCABULARY = queries.get("learn/vocabulary")
TIE_INCIDENT = queries.get("learn/tie_incident")
TAKEN = queries.get("learn/taken_ids")
SCOPES = queries.get("learn/scopes")
SOURCES = queries.get("learn/sources")
RULE_TEXT = queries.get("rule_text")
LINKS = {
    "replaces": ("supersedes", "Replaces: {}"),
    "exception": ("exception_to", "An exception to: {}"),
    "both": (None, None),  # keep both; the two disagree, so the gate asks every time
}
MEMORY_FILE = ".agent/memory.md"
# Folders a build writes and often ships; a rule file is never written inside them.
BUILD_OUTPUT = {"dist", "build", "out", "node_modules", ".next", "target"}

SYSTEM = """The owner of a repository has just corrected a coding agent. Turn the correction into one rule the agent must follow from now on.

Fields:
- text: the rule as one short sentence an agent can follow, in the owner's terms.
- id: a short kebab-case name.
- effect: "forbid" (never do it), "ask_first" (ask the owner first), "require_first" (another action must be done first), or "allow" (it may be done without asking). A correction that says never, do not or don't is "forbid", even when it says whom to ask instead; "ask_first" is for actions that may go ahead once the owner says yes.
- governs: the action kinds the rule is about, from the vocabulary; the most general kind the rule really covers.
- requires: for require_first, the kinds that must be done first.
- only_for: when the rule is about some files only, the resource kinds from the vocabulary; otherwise [].
- when: a condition id from the vocabulary when the rule holds only then; otherwise null.
- scope: "global" (every repository on the machine), "repo" (this repository), "outside" (places outside it), or a folder path relative to the repository root. Use the narrowest place the correction is about.
- because: one sentence saying what happened, from the action and the correction.

Use only kind, resource and condition ids from the vocabulary. Reply with one JSON object: {"rule": {...}}."""


class LearnError(Exception):
    pass


def prompt_for(db: Db, correction: str, last: Mapping[str, Any] | None) -> str:
    kinds = [{k: v for k, v in dict(r).items() if v} for r in db.execute(VOCABULARY)]
    resources = sorted(({"id": r["id"], "files": list(r["globs"])} for r in db.execute(queries.get("resources"))), key=lambda r: r["id"])
    action = "none recorded in this session"
    if last:
        action = json.dumps({"kind": last["kind"], "target": last["target"] or "(the repository)", "text": last["text"],
                             "decision": last["verdict"]}, ensure_ascii=False)
    return "\n".join([
        "# Vocabulary",
        "Action kinds (a kind with a parent is a narrower case of it):", json.dumps(kinds, ensure_ascii=False),
        "Resource kinds:", json.dumps(resources, ensure_ascii=False),
        "Conditions:", json.dumps(CONDITIONS, ensure_ascii=False),
        "", "# The action the agent just took", action,
        "", "# The owner's correction", correction.strip(),
    ])


def _scope(db, scope):
    """(scope id, folder for the rule file, new scope rows) for the model's scope answer."""
    rows = {r["path"]: r["id"] for r in db.execute(SCOPES)}
    if scope == "global":
        return "global", None, []
    if scope == "outside":
        new = [] if "/" in rows else [{"id": "outside", "parent": "global", "path": "/"}]
        return rows.get("/", "outside"), None, new
    if scope == "repo":
        if "" in rows:
            return rows[""], "", []
        return "repo", "", [{"id": "repo", "parent": "global", "path": ""}]
    if scope in rows:
        return rows[scope], scope, []
    parent = gate.scope_of(db, scope)
    return f"path:{scope}", scope, [{"id": f"path:{scope}", "parent": parent, "path": scope}]


def _checked_scope(scope, root):
    """The model's scope, refused when it names a folder outside the repository or a hidden one.

    The rule is written to that folder's AGENTS.md, so a scope such as ../x or .git would
    write outside the repository or into Git's or Rulegate's own files.
    """
    raw = str(scope or "repo").strip()
    if raw in ("global", "repo", "outside", ""):
        return raw or "repo"
    parts = raw.replace("\\", "/").strip("/").split("/")
    if raw.startswith(("/", "~")) or any(p in ("", ".", "..") or p.startswith(".") for p in parts):
        raise LearnError(f"The model's scope {raw!r} is not a folder inside the repository; no rule was written.")
    root = Path(root).resolve()
    if not (root / "/".join(parts)).resolve().is_relative_to(root):
        raise LearnError(f"The model's scope {raw!r} leads outside the repository; no rule was written.")
    return "/".join(parts)


def _ignored(root, folder):
    """True when Git ignores the folder (a path relative to root). False when Git is missing or root is no repository."""
    try:
        done = subprocess.run(["git", "-C", str(root), "check-ignore", "--", folder, folder + "/"],
                              capture_output=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0


def _rule_folder(root, folder):
    """The folder whose AGENTS.md holds a rule for `folder`: the folder itself, or, when it is a build
    output or ignored by Git, the nearest folder above that is neither."""
    parts = folder.split("/") if folder else []
    for n in range(len(parts)):
        here = "/".join(parts[:n + 1])
        if parts[n] in BUILD_OUTPUT or _ignored(root, here):
            return "/".join(parts[:n])
    return folder


def _append(path, lines):
    """Append lines to a rule file; return the line number of the first one."""
    path.parent.mkdir(parents=True, exist_ok=True)
    old = path.read_text() if path.exists() else "# Rules learned from corrections\n"
    if not old.endswith("\n"):
        old += "\n"
    if old.strip() and not old.endswith("\n\n"):
        old += "\n"
    store.write_whole(path, old + "\n".join(lines) + "\n")
    return len(old.splitlines()) + 1


def learn(db: Db, root: Path | str, correction: str, session: str, complete: Callable[[str, str], str],
          today: str | None = None) -> dict:
    """Draft, check and add the rule. Returns a dict describing it, with any conflicts.

    complete(system, prompt) -> reply text: an llm.Recorder in normal use.
    """
    if not correction.strip():
        raise LearnError("The correction is empty.")
    today = today or date.today().isoformat()
    last = next(iter(db.execute(LAST_ACTION, {"session": session})), None)
    try:
        draft = ask_json(complete, SYSTEM, prompt_for(db, correction, last)).get("rule") or {}
    except ModelError as error:
        raise LearnError(str(error)) from None

    known_kinds = {r["id"] for r in db.execute(VOCABULARY)}
    known_resources = {r["id"] for r in db.execute(queries.get("resources"))}
    text = " ".join(str(draft.get("text") or "").split())
    governs = [k for k in draft.get("governs") or [] if k in known_kinds]
    if not text or draft.get("effect") not in EFFECTS or not governs:
        raise LearnError(f"The model's draft is not a usable rule: {json.dumps(draft, ensure_ascii=False)[:300]}")

    taken = {r["id"] for r in db.execute(TAKEN)}
    scope_id, folder, new_scopes = _scope(db, _checked_scope(draft.get("scope"), root))
    place = None if folder is None else _rule_folder(root, folder)
    file = MEMORY_FILE if place is None else (f"{place}/AGENTS.md" if place else "AGENTS.md")
    sources = {r["file"]: r["id"] for r in db.execute(SOURCES)}
    new_sources = [] if file in sources else [{"id": unique(slug(file), taken), "file": file, "author": "owner, by correction"}]
    source_id = sources.get(file) or new_sources[0]["id"]

    because = " ".join(str(draft.get("because") or "").split()) or f"The owner corrected the agent: {correction.strip()}"
    incident = {"id": unique(slug(because, 5), taken), "on": today, "text": because}
    rule = {
        "id": unique(slug(draft.get("id") or text), taken), "text": text, "effect": draft["effect"], "governs": governs,
        "requires": [k for k in draft.get("requires") or [] if k in known_kinds],
        "only_for": [r for r in draft.get("only_for") or [] if r in known_resources],
        "when": draft.get("when") if draft.get("when") in CONDITIONS else None,
        "scope": scope_id, "source": source_id, "created": today, "because_of": [incident["id"]],
    }
    if rule["effect"] == "require_first" and not rule["requires"]:
        raise LearnError("The model's draft says something must be done first but names no known action to do; "
                         f"no rule was written: {json.dumps(draft, ensure_ascii=False)[:300]}")
    data = {"scopes": new_scopes, "sources": new_sources, "incidents": [incident], "rules": [rule]}
    try:
        store.check(db, data)
    except store.RuleSetError as error:
        raise LearnError(f"The model's draft is not a usable rule ({error}); no rule was written.") from None
    where = "" if place == folder else f" It applies in {folder}/."
    rule["line"] = _append(Path(root) / file, [f"- {text}", f"  - Since {today}.{where} {because}"])
    store.load(db, data)
    if last:
        db.execute(TIE_INCIDENT, {"incident": incident["id"], "session": session, "seq": last["seq"]})

    problems = [(name, [r for r in rows if rule["id"] in (r.get("rule"), r.get("other"))]) for name, _, rows in health.run(db)]
    problems = [(name, rows) for name, rows in problems if rows]
    conflicts = []
    for name, rows in problems:
        if name == "conflict":
            for row in rows:
                other = row["other"] if row["rule"] == rule["id"] else row["rule"]
                conflicts.append({"id": other, "text": db.execute(RULE_TEXT, {"id": other}).single()["text"]})
    return {"rule": rule, "file": file, "incident": incident, "action": dict(last) if last else None,
            "problems": problems, "conflicts": conflicts}


def link(db: Db, root: Path | str, result: dict, choice: dict) -> dict:
    """Settle the new rule's conflicts: it replaces the other rule, is an exception to it, or both stay and the gate asks.

    choice: one of LINKS for every conflict, or {other rule id: one of LINKS}.
    """
    choices = choice if isinstance(choice, dict) else {c["id"]: choice for c in result["conflicts"]}
    if any(c not in LINKS for c in choices.values()):
        raise LearnError(f"Choose one of: {', '.join(LINKS)}.")
    rule, notes = dict(result["rule"]), []
    for other in result["conflicts"]:
        key, note = LINKS[choices.get(other["id"], "both")]
        if key:
            rule.setdefault(key, []).append(other["id"])
            notes.append(f"  - {note.format(other['text'])}")
    if notes:
        store.load(db, {"rules": [rule]})
        path = Path(root) / result["file"]
        lines = path.read_text().splitlines()
        at = rule["line"] + 1  # after the "Since" note under the rule line
        lines[at:at] = notes
        store.write_whole(path, "\n".join(lines) + "\n")
    return dict(result, rule=rule, linked=choices)
