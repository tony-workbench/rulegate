"""Find problems in the rule set itself, and explain where a rule came from."""

import json
from collections.abc import Iterable
from pathlib import Path
from urllib.parse import quote

from . import queries
from .queries import Db

CHECKS = queries.checks()

WHY = queries.get("health/why")
RULED_KINDS = queries.get("health/ruled_kinds")
# Bare commands the classifier reads as a flagged form itself: `git reset COMMIT` moves the branch as --mixed.
READ_BARE = {("git", "reset")}


def run(db: Db) -> list[tuple[str, str, list]]:
    """Every problem found, as (name, advice, rows)."""
    return [(name, advice, [dict(r) for r in db.execute(query)]) for name, advice, query in CHECKS]


def why(db: Db, rule_id: str) -> dict | None:
    rows = [dict(r) for r in db.execute(WHY, {"id": rule_id})]
    return rows[0] if rows else None


def flag_only(db: Db) -> list[tuple[str, str, str]]:
    """Command patterns of a kind a rule governs that match only with a flag (`git reset` with --hard, --soft
    ...), while no pattern in the vocabulary reads the command without one: the bare command (`git reset
    HEAD~1`, which is --mixed) is then not read as that kind. Returns [(kind, command, flags)]; a pattern is
    fine when its bare command really does something else (sed without -i only prints)."""
    every = [json.loads(r["commands"] or "[]") for r in db.execute(queries.get("kinds"))]
    bare = {tuple(p["argv"]) for patterns in every for p in patterns if not p.get("flags_any")}
    bare |= READ_BARE
    found = []
    for row in db.execute(RULED_KINDS):
        for pattern in json.loads(row["commands"] or "[]"):
            if pattern.get("flags_any") and tuple(pattern["argv"]) not in bare:
                found.append((row["id"], " ".join(pattern["argv"]), " ".join(pattern["flags_any"])))
    return sorted(set(found))


SOURCE = "MATCH (r:Rule {id: $id}) OPTIONAL MATCH (r)-[:STATED_IN]->(s:Source) RETURN s.file AS file, r.line AS line"


def slug(name: str) -> str:
    return "-".join(name.lower().split())


def sarif(db: Db, results: Iterable[tuple], root: Path, rules_file: Path | str | None = None) -> dict:
    """The problems as a SARIF 2.1.0 log. Each one points at the line of the rule file where its rule is written;
    a rule written outside the repository (in the home folder) points at the rule set file instead. Code scanning
    reads each place from the top of the checkout, where health runs, so a file in `root` is named from there."""
    here = Path.cwd().resolve()

    def uri(path):
        full = Path(path).resolve()
        return quote((full.relative_to(here) if full.is_relative_to(here) else Path(path)).as_posix())

    fallback = uri(rules_file) if rules_file else "AGENTS.md"
    checks, out = {}, []
    for name, advice, rule, message, where in results:
        checks.setdefault(slug(name), {"id": slug(name), "name": name, "shortDescription": {"text": name},
                                       "help": {"text": advice}})
        file, line = fallback, 1
        if where:
            file, _, number = where.rpartition(":")
            line = int(number) if number.isdigit() else 1
        elif rule:
            row = db.execute(SOURCE, {"id": rule}).single()
            if row and row["file"]:
                file, line = row["file"], row["line"] or 1
        if file.startswith(("~", "/")) or not (Path(root) / file).is_file():
            file, line = fallback, 1
        elif (Path(root) / file).resolve().is_relative_to(here):
            file = uri(Path(root) / file)
        else:
            file = quote(file)
        out.append({"ruleId": slug(name), "level": "warning",
                    "message": {"text": (f"{rule}: " if rule else "") + message},
                    "locations": [{"physicalLocation": {"artifactLocation": {"uri": file},
                                                        "region": {"startLine": max(int(line), 1)}}}]})
    return {"$schema": "https://json.schemastore.org/sarif-2.1.0.json", "version": "2.1.0",
            "runs": [{"tool": {"driver": {"name": "rulegate", "informationUri": "https://github.com/tony-workbench/rulegate",
                                          "rules": list(checks.values())}},
                      "results": out}]}
