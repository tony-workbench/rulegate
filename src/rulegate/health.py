"""Find problems in the rule set itself, and explain where a rule came from."""

import json

from . import queries

CHECKS = queries.checks()

WHY = queries.get("health/why")
RULED_KINDS = queries.get("health/ruled_kinds")
# Bare commands the classifier reads as a flagged form itself: `git reset COMMIT` moves the branch as --mixed.
READ_BARE = {("git", "reset")}


def run(db):
    """Every problem found, as (name, advice, rows)."""
    return [(name, advice, [dict(r) for r in db.execute(query)]) for name, advice, query in CHECKS]


def why(db, rule_id):
    rows = [dict(r) for r in db.execute(WHY, {"id": rule_id})]
    return rows[0] if rows else None


def flag_only(db):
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
