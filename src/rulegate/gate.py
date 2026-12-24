"""Decide whether an action may go ahead, and say which rules decided it."""

from __future__ import annotations

import os
import re
import shlex
from collections.abc import Collection
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from . import queries
from .queries import Db

if TYPE_CHECKING:
    from .classify import Action

APPLICABLE = queries.get("gate/applicable")

# The deepest scope that contains the target path. A scope whose path is "/"
# holds everything outside the repository.
SCOPE_OF = queries.get("gate/scope_of")

CREATED_IN_SESSION = queries.get("gate/created_in_session")

# Session history is tied into the graph. Each action is AT its target's :Path node, and paths
# hang INSIDE their folders up to '' (the repository), so "this backup covers that file" is a
# walk up the path tree. Each action is also ON the innermost scope holding its target.
PLACE = queries.get("gate/place")
RECORD = queries.get("gate/record")
# An edit that ran (or is allowed to) is joined by STALES to every earlier action of its session
# whose target holds what it changed. Deleting files after a backup (kinds marked removes, after
# one marked copies) leaves the copy whole, so it is no STALES edge.
STALE = queries.get("gate/stale")

# A prerequisite counts only if it ran and worked on something that covers the
# target, and no STALES edge reaches it from an edit inside the target: a review of
# the repo is stale once any file changes, a backup of a folder only once the file
# about to be deleted changed.
PREREQUISITE_DONE = queries.get("gate/prerequisite_done")
NAMED_NOTHING = queries.get("gate/named_nothing")

# When a tool call is not allowed as a whole, none of its actions ran.
HOLD_CALL = queries.get("gate/hold_call")
FORGET_CALL = queries.get("gate/forget_call")

CREATES = queries.get("gate/creates")

# The owner approved a call the hook asked about, and it ran.
RAN = queries.get("gate/ran")
# A call ran and worked, so what it surely did is done.
FINISHED = queries.get("gate/finished")
FINISHED_SHOWN = queries.get("gate/finished_shown")
PIPE_HID = queries.get("gate/pipe_hid")
# A file tool call that failed changed no file: it makes nothing stale.
UNCHANGED = queries.get("gate/unchanged")
FILE_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}

# A change over a whole folder whose files are not known one by one (git pull, git checkout BRANCH,
# git stash pop): marked `over` in the history, it makes stale every earlier prerequisite inside that
# folder, not only those that hold it (see prerequisite).
MARK_OVER = """
MATCH (:Session {id: $session})-[:DID]->(a:Action {call: $call, step: $step})
SET a.over = true
"""
CHANGED_OVER = """
MATCH (:Session {id: $session})-[:DID]->(w:Action {over: true})
WHERE w.seq > $seq AND (w.verdict = 'allow' OR w.ran = true) AND NOT coalesce(w.failed, false)
  AND NOT (w.call = $call AND w.part = $part)
  AND (w.target = '' OR $target = w.target OR $target STARTS WITH w.target + '/')
RETURN w.target AS target, w.text AS text
"""
# Why the files of an action told in words are not known (search.read_step): such an action keeps its forbids.
IN_WORDS = "described in words, so the files are not known"
SCOPE_PATH = "MATCH (s:Scope {id: $id}) RETURN s.path AS path"

# The system's folders for temporary files. A file there is thrown away like a cache, so a rule
# for every file (back up before deleting) does not reach it; a rule that names it still does.
TEMP_FOLDERS = ("/tmp", "/private/tmp", "/var/tmp", "/private/var/tmp", "/var/folders", "/private/var/folders")


def temp_folders() -> list[str]:
    found = list(TEMP_FOLDERS)
    for name in ("TMPDIR", "TEMP", "TMP"):
        value = os.environ.get(name)
        if value and os.path.isabs(value) and os.path.normpath(value) != "/":
            found.append(os.path.normpath(value))
            found.append(os.path.realpath(value))
    return found


def in_temp(target: str, root: str | None = None) -> bool:
    """True for a path outside the repository that is inside a temporary folder (not the folder itself).

    When the repository itself is inside that temporary folder, the folder is where the owner works, so paths in
    it are not taken as throwaway."""
    if not target or not target.startswith("/"):
        return False
    target = os.path.normpath(target)
    for folder in temp_folders():
        inside = folder.rstrip("/") + "/"
        if target.startswith(inside):
            if root and any((os.path.normpath(r) + "/").startswith(inside) for r in (root, os.path.realpath(root))):
                return False
            return True
    return False


RESTRICTIVE = {"forbid", "ask_first", "require_first"}
HEADS = {"allow": "ALLOW", "do_first": "DO FIRST", "ask": "ASK THE OWNER", "block": "BLOCK"}


@dataclass
class Verdict:
    decision: str  # allow | do_first | ask | block
    action: Action
    scope: str = ""
    decisive: list = field(default_factory=list)   # rules that produced the decision
    set_aside: list = field(default_factory=list)  # (rule, reason) for rules that applied but lost
    do_first: list = field(default_factory=list)   # (required kind, reason it is not met)
    conflicts: list = field(default_factory=list)  # pairs of rule ids that disagree with no way to rank them
    notes: list = field(default_factory=list)      # reasons that do not come from a rule
    guides: list = field(default_factory=list)     # rules on how to do it, which never change the decision

    def explain(self) -> str:
        what = self.action.kind or "a command"
        lines = [f"{HEADS[self.decision]}: {what} {self.action.target or self.action.place or '(this repo)'}"]
        for note in self.notes:
            lines.append(f"  note: {note}")
        for kind, reason in self.do_first:
            lines.append(f"  first: {kind} ({reason})")
        for rule in self.decisive:
            lines.append(f"  rule: {rule['text']}  [{', '.join(rule['source'])}]")
            for why in rule["why"]:
                lines.append(f"    why: {why}")
        for a, b in self.conflicts:
            lines.append(f"  these two rules disagree and nothing ranks them: {a} / {b}")
        for rule, reason in self.set_aside:
            lines.append(f"  set aside: {rule['text']} ({reason})")
        for rule in self.guides:
            lines.append(f"  keep in mind: {rule['text']}  [{', '.join(rule['source'])}]")
        return "\n".join(lines)

    def to_dict(self) -> dict:
        return {
            "decision": self.decision,
            "kind": self.action.kind,
            "target": self.action.target,
            "scope": self.scope,
            "rules": [r["id"] for r in self.decisive],
            "set_aside": [{"rule": r["id"], "reason": why} for r, why in self.set_aside],
            "do_first": [{"kind": k, "reason": why} for k, why in self.do_first],
            "conflicts": [list(pair) for pair in self.conflicts],
            "notes": list(self.notes),
            "guides": [r["id"] for r in self.guides],
        }


def _specificity(rule):
    return (rule["scope_dist"], rule["kind_dist"], 0 if (rule["narrowed"] or rule["when"]) else 1)


def _when_holds(db, rule, action, session):
    def created(path):
        row = db.execute(CREATED_IN_SESSION, {"session": session, **_where(path)}).single()
        return bool(row and row["yes"])
    if rule["when"] == "target_is_new":
        # A file this session made is still new: adding a migration and then fixing it is adding one.
        return not action.exists or bool(action.target) and created(action.target)
    if rule["when"] == "target_created_in_session":
        if created(action.target):
            return True
        # A folder that was there before, whose every file the session made, holds only the session's work.
        held = getattr(action, "holds", None)
        return bool(held) and all(created(path) for path in held)
    if rule["when"] == "hand_edit":
        # A code generator writing its output folder anew (the regeneration such a rule asks for) is not an edit
        # by hand; every other change is.
        return not getattr(action, "regenerated", False)
    return None  # a condition this version does not know


def chain(path: str) -> list[str]:
    """The path, then each folder above it, up to '' (the repository): "src/a.py" -> ["src/a.py", "src", ""].

    A folder holds exactly the paths that start with it and a slash. '' holds every path in the
    repository; a path outside it (absolute) goes up to "/" instead, so a change in /tmp is never
    a change inside the repository: "/tmp/x" -> ["/tmp/x", "/tmp", "/"].
    """
    out = [path]
    if path.startswith("/"):
        while path != "/":
            path = path.rsplit("/", 1)[0] or "/"
            out.append(path)
        return out
    while path:
        path = path.rsplit("/", 1)[0] if "/" in path else ""
        out.append(path)
    return out


def place(db: Db, target: str) -> str:
    """Give a target (as the history writes it, redacted) its :Path node in the path tree. Returns it."""
    target = redact(target or "")
    db.execute(PLACE, {"chain": chain(target)})
    return target


def _where(target):
    """The parameters the history walks start from: the target as the history writes it, and its chain."""
    target = redact(target or "")
    return {"target": target, "chain": chain(target)}


def prerequisite(db: Db, session: str, required: str, target: str, call: str = "", assured: Collection[int] = (),
                 part: int = 0) -> dict | None:
    """The latest action of the required kind on something covering the target, with the edits that made it stale."""
    rows = list(db.execute(PREREQUISITE_DONE, {"session": session, "required": required, **_where(target),
                                               "call": call, "assured": list(assured), "part": part}))
    if not rows:
        return None
    row = dict(rows[0])
    over = list(db.execute(CHANGED_OVER, {"session": session, "seq": row["seq"], "call": call, "part": part,
                                          "target": redact(target or "")}))
    if over:
        row["changed_after"] = list(row["changed_after"]) + [r["target"] for r in over]
        row["changed_by"] = list(row.get("changed_by") or []) + [r["text"] for r in over]
    return row


def not_done(db: Db, session: str, required: str, target: str, call: str = "", assured: Collection[int] = ()) -> str:
    """Why a required step does not count: never done, or run with no files named (`./scripts/backup.sh`
    alone), which counts for no file; then the way to make it count is said, so the agent does not run the
    same thing again."""
    rows = list(db.execute(NAMED_NOTHING, {"session": session, "required": required, "call": call,
                                           "assured": list(assured)}))
    if not rows:
        piped = list(db.execute(PIPE_HID, {"session": session, "required": required}))
        if piped:
            return (f"`{(piped[0]['text'] or '').strip()}` ran, but the pipe hid the exit code; "
                    "run it without the pipe")
        return "not done in this session"
    ran = (rows[0]["text"] or "").strip()
    return (f"`{ran}` names no files, so it counts for none; run it naming the files: "
            f"`{ran} {shlex.quote(target or '.')}`")


def scope_of(db: Db, target: str) -> str:
    rows = list(db.execute(SCOPE_OF, {"target": target}))
    return rows[0]["id"] if rows else "global"


def check(db: Db, action: Action, session: str = "default", in_words: bool = False, call: str = "",
          assured: Collection[int] = ()) -> Verdict:
    """Decide one action. Reads only.

    `in_words` is for an action told in plain words with no files named: a forbid that covers
    only one folder inside what it reaches may or may not apply, so it asks instead of blocking.
    `call` and `assured` name the actions earlier in the same tool call that have surely worked
    when this one runs (by their place in the call), which count as done for it.
    """
    if not action.kind:
        return Verdict("ask", action, notes=[action.unknown or "this tool call could not be read"])
    scope = scope_of(db, action.target)
    params = {
        "scope": scope, "kind": action.kind, "target": action.target, "subtree": bool(action.subtree),
        "resources": action.resources, "all_resources": [] if action.unknown else action.all_resources,
        "destinations": list(getattr(action, "destinations", None) or []),
    }
    rows = [dict(r) for r in db.execute(APPLICABLE, params)]
    if getattr(action, "data_only", False):
        rows = [r for r in rows if r["narrowed"]]
    verdict = Verdict("allow", action, scope)

    live = {}
    for rule in rows:
        if rule["superseded_by"]:
            verdict.set_aside.append((rule, f"replaced by {rule['superseded_by'][0]}"))
        elif rule["effect"] == "allow" and rule["inner"]:
            verdict.set_aside.append((rule, "it covers only part of what this action reaches"))
        elif rule["when"] and (holds := _when_holds(db, rule, action, session)) is not True:
            if holds is None and rule["effect"] in RESTRICTIVE:
                # an unknown condition never lifts a restriction, and never grants an allow
                verdict.notes.append(f"{rule['id']} holds only when {rule['when']!r}, which this version cannot check; applied anyway")
                live[rule["id"]] = rule
            else:
                continue
        else:
            live[rule["id"]] = rule

    allows = [r for r in live.values() if r["effect"] == "allow"]
    verdict.guides = [r for r in live.values() if r["effect"] == "guide"]
    standing = []
    for rule in live.values():
        if rule["effect"] not in RESTRICTIVE:
            continue
        named = [e for e in rule["exceptions"] if e in live]
        closer = [a for a in allows if _specificity(a) < _specificity(rule)]
        if named and not rule["inner"]:
            verdict.set_aside.append((rule, f"{named[0]} is an exception to it"))
        elif closer and not rule["inner"]:
            verdict.set_aside.append((rule, f"{closer[0]['id']} is more specific"))
        else:
            standing.append(rule)
            for a in allows:
                if _specificity(a) == _specificity(rule):
                    verdict.conflicts.append((rule["id"], a["id"]))

    if getattr(action, "throwaway", False):
        # A file in the system's temporary folder is thrown away like a cache: a step required before
        # acting on every file (a backup) is not needed for it, unless the rule names that place.
        # A rule asking before writes outside the repository still reaches a named file there
        # (/tmp/notes.txt): the folder is shared, and the owner's rule says outside. Only the fresh file
        # `$(mktemp)` makes for the call is left alone (classify does not count it as an action).
        row = db.execute(SCOPE_PATH, {"id": scope}).single()
        here = (row and row["path"]) or ""
        temp_scope = any(here == f or here.startswith(f.rstrip("/") + "/") for f in temp_folders())
        for rule in [r for r in standing if r["effect"] == "require_first"]:
            if rule["narrowed"] or (temp_scope and rule["scope_dist"] == 0):
                continue
            standing.remove(rule)
            verdict.set_aside.append((rule, "the file is in the system's temporary folder, which is thrown away"))
    forbids = [r for r in standing if r["effect"] == "forbid"]
    asks = [r for r in standing if r["effect"] == "ask_first"]
    if getattr(action, "maybe", False) and forbids:
        # A tool run over a folder (a formatter) may or may not change this file inside it.
        for rule in forbids:
            verdict.notes.append(f"the command names a folder that holds this file and may leave it unchanged: {rule['text']}")
        asks += forbids
        forbids = []
    if in_words and not action.target and forbids and all(r["inner"] for r in forbids):
        for rule in forbids:
            verdict.notes.append(f"no files named, so this may or may not reach the folder of: {rule['text']}")
        asks += forbids
        forbids = []
    if (action.unknown and not action.target and not in_words and action.unknown != IN_WORDS and forbids
            and all(r["inner"] or r["narrowed"] for r in forbids)):
        # The files are not known: a forbid on one folder inside what the action may reach, or on one kind of
        # file, may or may not apply, so the owner is asked rather than the call blocked for a rule that
        # probably has nothing to do with it.
        for rule in forbids:
            verdict.notes.append(f"the files are not known, so this may or may not reach what this rule keeps: {rule['text']}")
        asks += forbids
        unsure_forbids, forbids = forbids, []
    else:
        unsure_forbids = []
    unmet = []
    for rule in standing:
        if rule["effect"] != "require_first":
            continue
        for required in rule["requires"]:
            done = prerequisite(db, session, required, action.target, call, assured, getattr(action, "part", 0))
            if not done:
                unmet.append((rule, required, not_done(db, session, required, action.target, call, assured)))
            elif done["changed_after"]:
                files = ", ".join(sorted(set(t or "(this repo)" for t in done["changed_after"]))[:3])
                unmet.append((rule, required, f"done, but then you changed {files}"))

    if forbids:
        verdict.decision, verdict.decisive = "block", forbids
    elif unsure_forbids:
        verdict.decision, verdict.decisive = "ask", asks
    elif unmet:
        verdict.decision = "do_first"
        verdict.decisive = list({r["id"]: r for r, _, _ in unmet}.values())
        verdict.do_first = [(required, reason) for _, required, reason in unmet]
    elif asks or verdict.conflicts:
        verdict.decision = "ask"
        ids = {a for pair in verdict.conflicts for a in pair}
        verdict.decisive = asks + [r for r in live.values() if r["id"] in ids and r not in asks]
    else:
        verdict.decisive = allows + [r for r in standing if r["effect"] == "require_first"]
        if action.unknown:
            verdict.decision = "ask"
            verdict.notes.append(f"cannot tell which files this touches: {action.unknown}")
    return verdict


# Things in a command that look like a key, token or password. `keep` is the part left
# visible (a variable name, a flag, a user name in a URL); `secret` is replaced.
SECRET = re.compile(
    r"(?P<secret>(?:sk-ant-|sk-|ghp_|gho_|ghs_|github_pat_|xox[abps]-|AIza|GOCSPX-|ya29\.|AKIA|glpat-)[A-Za-z0-9_\-.]{8,})"
    r"|(?P<keep1>(?i:bearer|basic)\s+)(?P<secret1>[A-Za-z0-9_\-.=+/]{12,})"
    # NAME=value where the name says key, token, secret or password (DB_PASS, API_KEY, GH_TOKEN, db_pwd)
    r"|(?P<keep2>\b[A-Za-z0-9_]*(?i:key|token|secret|passw(?:or)?d|(?<![A-Za-z])pass(?![A-Za-z])|(?<![A-Za-z])pwd(?![A-Za-z])"
    r"|credential)[A-Za-z0-9_]*\s*[=:]\s*['\"]?)(?P<secret2>[^\s'\"]+)"
    r"|(?P<keep3>--(?i:password|passwd|pass|token|api-key|secret|cookie)[= ])(?P<secret3>\S+)"
    r"|(?P<keep4>://[^/\s:@]+:)(?P<secret4>[^@\s/]+)(?=@)"
    # a token as the whole user part of a URL (https://TOKEN@host); ssh's usual git@ is not one
    r"|(?P<keep10>://)(?!git@)(?P<secret10>[^/\s:@'\"]+)(?=@)"
    # curl -u user:pass, --user user:pass, -uuser:pass (only for programs where -u is a user and password)
    r"|(?P<keep5>\b(?:curl|wget|http|https|xh|aria2c|lftp|ftp)\b[^|;&\n]*?(?<![\w-])(?:-u\s*|--user[=\s]+)['\"]?[^\s:'\"]+:)"
    r"(?P<secret5>[^\s'\"]+)"
    # http -a user:pass, --auth=user:pass, xh -A bearer -a TOKEN (HTTPie and xh)
    r"|(?P<keep12>(?<![\w-])(?:https?|xhs?)\s[^|;&\n]*?(?<![\w-])(?:-a\s*|--auth[=\s]+)['\"]?(?:[^\s:'\"]+:)?)"
    r"(?P<secret12>[^\s'\"]+)"
    # mysql -pPASS (a password joined to -p; -p followed by a space asks for one)
    r"|(?P<keep6>\b(?:mysql\w*|mariadb\w*)\b[^|;&\n]*?\s-p)(?P<secret6>[^\s'\"]+)"
    # Authorization: token X, Bearer X, Basic X, or the value alone
    r"|(?P<keep7>(?i:authorization)\s*:\s*(?:[A-Za-z]+\s+)?)(?P<secret7>[^\s'\"]+)"
    # sshpass -p X, docker login -p X, redis-cli -a X: the password follows the option, with or without a space
    r"|(?P<keep8>\b(?:sshpass\b[^|;&\n]*?\s-p|(?:docker|podman|nerdctl|buildah|helm)\b[^|;&\n]*?\blogin\b[^|;&\n]*?\s-p"
    r"|redis-cli\b[^|;&\n]*?\s-a)\s*)(?P<secret8>[^\s'\"]+)"
    # aws configure set aws_secret_access_key X (and any other setting named like a secret)
    r"|(?P<keep9>\bconfigure\s+set\s+[\w.]*(?i:key|token|secret|password)[\w.]*\s+)(?P<secret9>\S+)"
    # Cookie: a=1; b=2 (the whole header value, up to the quote that ends it)
    r"|(?P<keep11>(?i:cookie)\s*:\s*)(?P<secret11>[^'\"\n]+)"
)


def redact(text: str) -> str:
    """The command text with anything that looks like a key, token or password hidden, for the history."""
    if not text:
        return text

    def hide(match):
        keep = next((v for k, v in match.groupdict().items() if k.startswith("keep") and v), "")
        return keep + "[hidden]"

    return SECRET.sub(hide, text)


def record(db: Db, action: Action, verdict: Verdict, session: str = "default", call: str = "", step: int = 0) -> None:
    """Add the action and its verdict to the session's history, as not done yet (see finished)."""
    created = False
    if action.kind and not action.exists:
        row = db.execute(CREATES, {"kind": action.kind}).single()
        created = bool(row and row["creates"])
    db.execute(RECORD, {
        "session": session,
        "call": call,
        "step": step,
        "part": getattr(action, "part", 0),
        "sure": bool(getattr(action, "sure", True)),
        "kind": action.kind,
        "target": place(db, action.target),
        "scope": verdict.scope,
        "verdict": verdict.decision,
        "created": created,
        "text": redact(action.text),
        "clean": getattr(action, "clean", None),
        "leaves": getattr(action, "leaves", None),
        "scratch": bool(getattr(action, "scratch", False)),
        "names_nothing": bool(getattr(action, "names_nothing", False)),
        "piped": bool(getattr(action, "piped", False)),
        "rules": [r["id"] for r in verdict.decisive],
    })
    if getattr(action, "over", False):
        db.execute(MARK_OVER, {"session": session, "call": call, "step": step})
    db.execute(STALE, {"session": session, "call": call})


def hold(db: Db, session: str, call: str) -> None:
    """Mark the actions of a tool call that was not allowed as not run."""
    db.execute(HOLD_CALL, {"session": session, "call": call})


def forget(db: Db, session: str, call: str) -> None:
    """Take a call's actions out of the history again (a `rulegate check` that only previewed it)."""
    db.execute(FORGET_CALL, {"session": session, "call": call})


def ran(db: Db, session: str, call: str) -> None:
    """Mark the actions of a call the owner approved as run, so they count as changes."""
    db.execute(RAN, {"session": session, "call": call})
    db.execute(STALE, {"session": session, "call": call})


def finished(db: Db, session: str, call: str, ok: bool, changed: bool = True, shown: bool = False) -> None:
    """A call ran: what it changed counts as changed, and if it worked, what it surely did counts as done.

    Until then an allowed action is only pending: a backup that failed, was stopped, or whose
    failure the command hides (`backup || true`) is never a backup. With `changed` False the call
    changed nothing (an Edit or Write that failed writes no file), so it makes nothing stale. With `shown`
    the call's output shows that a run whose exit code a pipe hid worked (cli.output_shows_success).
    """
    ran(db, session, call)
    if ok:
        db.execute(FINISHED, {"session": session, "call": call})
        if shown:
            db.execute(FINISHED_SHOWN, {"session": session, "call": call})
    elif not changed:
        db.execute(UNCHANGED, {"session": session, "call": call})
