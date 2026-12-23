"""Find the action kinds and rules that fit an action described in plain words.

Two searches run in one Cypher statement and are fused by reciprocal rank:
full-text search on the words of each kind's description and each rule's text,
and vector search on a vector stored on the same nodes. The vector is made here,
in plain Python, by hashing the words and their three-letter pieces into a fixed
number of slots; no model or key is involved. It lets "deleting" find "delete"
and "deploy" find "deployment" where the full-text index needs the same word.
When the optional local model is installed (meaning.py), a third search runs in
the same statement on the model's vectors, which can match words that share no
letters ("wipe the scratch area" and "delete files recursively").
`rules_for` then keeps only the rules that reach the given folder, by the same
walk up the folder tree that every decision uses.

A narrower kind (vcs.push.force under vcs.push) shares most of its words with
the kind it narrows, so the searches can rank it first for words that only say
the broader thing ("push"). `kinds_for` therefore ranks a narrower kind just
below the kind it narrows when its own words (those its description and id have
and its parent's do not, such as "force" or "overwriting") are not said.

`read_step` turns one step told in words into the action to decide: the kind,
and the files where the words name them, by a path, a file or folder at the top
of the repository, or a resource kind ("the build output" is a cache, "the
orders export" is customer data in data/orders), so rules limited to that kind
of file apply.
"""

from __future__ import annotations

import hashlib
import math
import os
import re
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

from . import gate, meaning, queries
from .queries import Db

if TYPE_CHECKING:
    from .classify import Action

SIZE = 512  # slots in a vector
POOL = 20  # hits taken from each search before fusing
FLOOR = 0.54  # vector scores run from 0 to 1, and 0.5 means no likeness
SCHEMA = queries.many("search/schema")
KINDS = queries.get("search/kinds")
RULES = queries.get("search/rules")
NARROWER = queries.get("search/narrower")
RESOURCES = queries.get("resources")

WORD = re.compile(r"[a-z0-9]+")
# Words that say nothing about which action is meant.
STOP = set("""a an and any are as at be by for from i if in into is it its me my of off on or our out so that the
their them then this to up we with you your all every everything some each please just now also should could
can""".split())


# Common words for the same action, so "wipe" can find a kind described as "delete".
# Only the words of a search are widened this way, never the stored descriptions.
SAME = [
    "read open view look see show display print cat inspect examine peek browse glance skim less head tail",
    "write edit change modify update create save touch patch append fix typo sed overwrite",
    "delete remove erase wipe purge clear clean drop rm nuke destroy discard prune trash unlink rmdir",
    "upload send copy transfer export share sync scp rsync off",
    "upload export sftp ftp bucket s3 gcs",
    "download fetch grab curl wget internet url http https dataset",
    "install add upgrade bump dependency library package module requirements pip poetry cargo",
    "publish release ship launch distribute registry npm pypi crates",
    "publish send outside external public pastebin gist post portal transmit endpoint api vendor partner third",
    "deploy ship rollout production prod servers live helm chart k8s kubernetes",
    "test tests pytest suite spec unit jest mocha rspec vitest tox red green",
    "commit checkin",
    "rebase squash amend reset rewrite fixup history",
    "force overwrite clobber",
    "push github gitlab remote origin upstream",
    "migrate migration migrations schema alembic",
    "cancel kill stop abort terminate halt scancel qdel",
    "submit queue launch start schedule enqueue job sbatch qsub srun slurm pbs gpu partition",
    "run execute kick trigger launch start",
    "backup snapshot archive bak stash spare",
    "snapshot version versioned dvc checkpoint freeze",
    "validate verify lint quality expectations",
    "query sql select psql database db sqlite sqlite3 mysql poke",
    "apply provision terraform infrastructure",
    "plan preview dry simulate would noop nowrite",
    "pipeline etl ingestion ingest transform dagster airflow dag dbt prefect luigi",
    "drain cordon node nodes namespace namespaces ns kubectl",
    "notebook jupyter ipynb",
]
_SAME = {}
for _group in SAME:
    for _word in _group.split():
        _SAME.setdefault(_word, set()).update(w for w in _group.split() if w != _word)


# Words in SAME that name a program or a place rather than an action. In plain words "pip" or "npm"
# says what is meant; as the name of a command (`npm ci`, `cargo build`) it says nothing of what the
# command does, so with programs=False they are not widened. `export` and `open` are such programs too:
# `export FOO=1` sets a shell variable (it sends nothing anywhere) and `open .` shows a folder.
PROGRAMS = set("""pip poetry cargo npm pypi crates pytest jest mocha rspec vitest tox alembic helm k8s kubectl
terraform dvc dagster airflow dbt prefect luigi psql sqlite sqlite3 mysql sbatch qsub srun slurm pbs jupyter
github gitlab s3 gcs scp rsync sftp ftp curl wget export open""".split())


def widened(text: str, programs: bool = True) -> list[tuple[str, float]]:
    """[(word, weight)]: the words of `text` at full weight, the same-action words at half.

    Two words written apart that make one ("check in", "roll out") count as that word too. With
    programs=False, a program's name (PROGRAMS) counts only as itself.
    """
    found = {}
    raw = WORD.findall(text.lower())
    for word in words(text) + [a + b for a, b in zip(raw, raw[1:]) if a + b in _SAME]:
        found[word] = 1.0
    for word in list(found):
        if not programs and word in PROGRAMS:
            continue
        for other in sorted(_SAME.get(word, set()) | _SAME.get(stem(word), set())):
            found.setdefault(other, 0.5)
    return list(found.items())


def words(text: str) -> list[str]:
    return [w for w in WORD.findall(text.lower()) if w not in STOP]


def stem(word: str) -> str:
    """A rough stem: enough for "deleting", "deleted", "deletes" and "delete" to meet as "delet"."""
    for end in ("ing", "ed", "es", "s", "e"):
        if len(word) > len(end) + 2 and word.endswith(end):
            return word[: -len(end)]
    return word


def _slot(feature):
    digest = hashlib.blake2b(feature.encode(), digest_size=8).digest()
    return int.from_bytes(digest[:4], "little") % SIZE, 1.0 if digest[4] & 1 else -1.0


def embed(text: str, weighted: list[tuple[str, float]] | None = None) -> list[float] | None:
    """A unit vector of SIZE floats for `text`, or None when it has no words to go on.

    weighted: [(word, weight)] to use in place of the words of `text`.
    """
    vector = [0.0] * SIZE
    for word, scale in weighted if weighted is not None else [(w, 1.0) for w in words(text)]:
        root = stem(word)
        features = [("w:" + root, 1.0)]
        padded = f"<{root}>"
        features += [("t:" + padded[i:i + 3], 0.6) for i in range(len(padded) - 2)]
        for feature, weight in features:
            slot, sign = _slot(feature)
            vector[slot] += sign * weight * scale
    norm = math.sqrt(math.fsum(v * v for v in vector))  # fsum: the same last digit on every Python version
    return [v / norm for v in vector] if norm else None


def _query_words(text):
    """The words for the full-text index, widened and with stems added; no index operators get through."""
    found = []
    for word, _ in widened(text):
        root = stem(word)
        for form in (word, root, root + "e", root + "s", root + "es", root + "ed", root + "ing"):
            if form not in found:
                found.append(form)
    return " ".join(found)


def prepare(db: Db, fetch: bool = False) -> None:
    """Make the search indexes and fill in any vector that is missing. Safe to run again.

    fetch: let the local model download its file if it is installed but not on disk yet.
    """
    for statement in SCHEMA:
        db.execute(statement)
    for label, field in (("ActionKind", "description"), ("Rule", "text")):
        rows = list(db.execute(f"MATCH (n:{label}) WHERE n.vector IS NULL AND n.{field} IS NOT NULL "
                               f"RETURN n.id AS id, n.{field} AS text"))
        updates = [{"id": r["id"], "vector": embed(r["text"])} for r in rows]
        updates = [u for u in updates if u["vector"]]
        if updates:
            db.execute(f"UNWIND $rows AS row MATCH (n:{label} {{id: row.id}}) SET n.vector = row.vector", {"rows": updates})
        rows = list(db.execute(f"MATCH (n:{label}) WHERE n.meaning IS NULL AND n.{field} IS NOT NULL "
                               f"RETURN n.id AS id, n.{field} AS text"))
        found = meaning.vectors([r["text"] for r in rows], fetch=fetch) if rows else None
        if found:
            updates = [{"id": r["id"], "meaning": v} for r, v in zip(rows, found)]
            db.execute(f"UNWIND $rows AS row MATCH (n:{label} {{id: row.id}}) SET n.meaning = row.meaning",
                       {"rows": updates})


def _ready(db):
    """Fill in what a store is missing before a search, unless the store is read-only.

    A store opened read-only (the committed example stores) is searched as it is. It was built
    where the local model may not have been installed, so on a machine that has the model the
    nodes can lack its vectors; filling them in would be a write, which such a store refuses.
    """
    if getattr(db, "_rulegate_read_only", False):
        return
    try:
        prepare(db)
    except Exception as error:  # relate raises OperationalError; only the read-only refusal is expected
        if "ReadOnly" not in str(error):
            raise
        try:
            db._rulegate_read_only = True  # so the next search does not compute the vectors again
        except AttributeError:
            pass


def _params(text, limit):
    vector = embed(text, widened(text))
    if vector is None:
        return None
    found = meaning.vectors([text])
    return {"vector": vector, "words": _query_words(text), "pool": POOL, "floor": FLOOR, "limit": limit,
            "meaning": found[0] if found else None, "meaning_floor": meaning.floor(),
            "meaning_weight": float(meaning.weight())}


def kinds_for(db: Db, text: str, limit: int = 3) -> list[tuple[str, float, list]]:
    """[(kind id, score, found by)] for an action described in words, best first.

    A description that starts with a command the rule set knows ("head -n 50 data.csv",
    "sbatch train.sh on the gpu") is read the way a tool call is, so those kinds come first.
    """
    params = _params(text, limit)
    if params is None:
        return []
    _ready(db)
    # One place is always left to the search, so a command that only copies (cp src src.bak)
    # still lets the words find what the copy is for.
    found = [(kind, 1.0, ["command"]) for kind in _command_kinds(db, text)][:max(limit - 1, 1)]
    narrower = _distinguishing(db)
    hits = {}
    # A few more than needed, so the broader kind of a narrower one near the top is among them.
    for r in db.execute(KINDS, {**params, "limit": limit + len(found) + 3}):
        if r["id"] not in [kind for kind, _, _ in found]:
            hits[r["id"]] = [r["score"], r["found_by"]]
    # A narrower kind whose own words are not said ranks just below the kind it narrows, when
    # that kind is among the first few anyway (a broader kind far down is not a better reading).
    # On a tie, a narrower kind whose own words are said comes first when the kind it narrows
    # was found too ("overwrite the remote": vcs.push.force over file.write, with vcs.push found).
    first = list(hits)[:limit]
    said = {kind for kind, (parent, own) in narrower.items() if kind in hits and parent in hits and _says(text, own)}
    lowered = set()
    for kind, (parent, _) in narrower.items():
        if kind in hits and kind not in said and parent in first and hits[kind][0] >= hits[parent][0]:
            hits[kind][0] = hits[parent][0]
            lowered.add(kind)
    searched = sorted(((kind, score, how) for kind, (score, how) in hits.items()),
                      key=lambda hit: (-round(hit[1], 9), hit[0] in lowered, hit[0] not in said, hit[0]))
    return (found + searched)[:limit]


def _distinguishing(db):
    """{kind id: (parent id, its own words)} for each narrower kind.

    Its own words are the stems its description and the last part of its id have and its parent's
    description does not: "force" and "overwrit" for vcs.push.force under vcs.push.
    """
    found = {}
    for r in db.execute(NARROWER):
        own = _stems(f"{r['description'] or ''} {r['id'].split('.')[-1].replace('_', ' ')}")
        own -= _stems(r["parent_description"] or "")
        if own:
            found[r["id"]] = (r["parent"], own)
    return found


# Words the search leaves out but that tell a whole folder from one file ("and everything in it").
WHOLE = {"all", "every", "everything"}


def _stems(text):
    return {stem(w) for w in words(text) + [w for w in WORD.findall(text.lower()) if w in WHOLE]}


def _says(text, own):
    """Whether `text` says one of a kind's own words.

    A word counts when it is one of them, starts with one ("recursively", "forcepush"), or is
    in a same-action group headed by one ("clobber" in the group headed by "force"). A group
    headed by another action does not count, so "update" (a word for write) does not say
    "overwrite" and "push my update" is not a force push.
    """
    raw = WORD.findall(text.lower())
    told = set(words(text)) | {w for w in raw if w in WHOLE} | {a + b for a, b in zip(raw, raw[1:]) if a + b in _SAME}
    for word in told:
        s = stem(word)
        if any(s == w or (len(w) >= 4 and s.startswith(w)) or (len(s) >= 5 and w.startswith(s)) for w in own):
            return True
    return any(stem(group.split()[0]) in own and told & set(group.split()) for group in SAME)


_EMPTY = []


def _command_kinds(db, text):
    """The kinds a shell command line would be classified as, in order; [] for plain words."""
    from . import classify  # classify imports this module

    if not _EMPTY:
        _EMPTY.append(tempfile.mkdtemp(prefix="rulegate-words-"))
    try:
        actions = classify.classify(db, {"tool_name": "Bash", "tool_input": {"command": text}}, _EMPTY[0])
    except ValueError:  # unbalanced quotes in ordinary words
        return []
    kinds = []
    for action in actions:
        if action.kind and not action.unknown and action.kind not in kinds:
            kinds.append(action.kind)
    return kinds


# A word that is a path: it holds a slash, or it is a file name with an extension.
PATH_WORD = re.compile(r"^[\w.~-]*(?:/[\w.~*-]*)+$|^[\w-]+\.[a-z0-9]{1,5}$")
IN_WORDS = gate.IN_WORDS


def read_step(db: Db, root: Path | str, text: str) -> tuple[list[str], Action, bool]:
    """(kind ids best first, the classify.Action to decide, whether it is told only in words) for one step.

    The files are the path the words name, else a file or folder at the top of the repository
    they name ("back up src"), else the resource kind they name ("wipe the build output"). A resource
    kind named by a folder in one of its globs ("the orders export": data/orders/*) is that folder.
    A resource kind named without a folder is not a place, so rules for folders inside the repository
    are not reached by it, and a rule limited to that kind applies as it would to a command on its files.
    With nothing named, the files are not known.
    """
    from . import classify  # classify imports this module

    found = kinds_for(db, text, limit=3)
    kinds = [kind for kind, _, _ in found]
    if not found:
        return [], classify.Action("", "", unknown=f"no action kind fits {text!r}", text=text), False
    root = str(root)
    # What follows "except", "but", "apart from" ... is left alone, so it names no files to act on;
    # and words for the whole repository ("everything", "the whole repo") reach all of it, whatever
    # kind of file they also name.
    acted_on = LEFT_ALONE.split(text, maxsplit=1)[0]
    whole = bool(WHOLE_REPO & set(WORD.findall(acted_on.lower())) or WHOLE_PHRASE.search(acted_on))
    target, named = _named_path(root, acted_on), []
    if whole and target and not re.search(r"\b(?:in|inside|under|within|from|of)\s+(?:the\s+)?(?:folder\s+|directory\s+)?"
                                          + re.escape(target.rstrip("/")) + r"\b", acted_on):
        target = ""  # "delete src and everything else" reaches the whole repository; "everything in src" only src
    if not target and not whole:
        named, target = resources_named(db, acted_on)
    full = os.path.join(root, target) if target else root
    resources, every = [], []
    if target:
        resources, every = classify.Classifier(db, root).resource_kinds(target, full if os.path.isdir(full) else None)
    resources = sorted(set(resources) | set(named))
    every = sorted(set(every) | (set(named) if len(named) == 1 else set()))
    action = classify.Action(
        kinds[0], target, os.path.lexists(full), resources, every,
        subtree=os.path.isdir(full) if target else not named,
        unknown="" if target or len(named) == 1 else IN_WORDS, text=text,
        place="" if target or len(named) != 1 else f"(the {named[0]} files in this repo)",
    )
    # Words that reach the whole repository name its files: every file in it, so a forbid on a folder
    # inside it is met, as it is for a command that deletes the repository.
    return kinds, action, not target and not whole


# Words after which a step names what it leaves alone, not what it acts on.
LEFT_ALONE = re.compile(r"\b(?:except|but|apart from|aside from|other than|besides|excluding|without|keep|keeping|"
                        r"leave|leaving|not)\b", re.I)
# Words that make a step reach the whole repository.
WHOLE_REPO = {"everything", "anything", "entire", "whole"}
WHOLE_PHRASE = re.compile(r"\b(?:all|every)\s+(?:of\s+)?(?:the\s+)?(?:files?|folders?|directories|of\s+it|code)\b"
                          r"|\b(?:all|every)\s+(?:file|folder)s?\s+in\s+(?:the\s+|this\s+)?(?:repo|repository|project)\b", re.I)


def _named_path(root, text):
    """The path the words name: one written as a path, else the name of a file or folder at the top of `root`."""
    tokens = [w.strip("'\"") for w in text.split()]
    paths = [w for w in tokens if PATH_WORD.match(w.strip("'\",."))]
    if paths:
        return os.path.normpath(paths[0].strip(",."))
    try:
        top = set(os.listdir(root)) - {".rulegate", ".git"}
    except OSError:
        return ""
    for word in tokens:
        name = word.strip(",.;:!?()")
        if name in top and name.lower() not in STOP:
            return name
    return ""


def resources_named(db: Db, text: str) -> tuple[list[str], str]:
    """(resource kind ids the words name, the folder they name it by or "").

    A kind is named by its id ("customer data") or by the name in one of its globs ("build",
    "node_modules", ".env", "*.sqlite", the "orders" of data/orders/*), said as it is or as a plural.
    The folders a glob passes through on the way to that name are places, not the kind, so "src"
    does not name src/api/generated/*. The folder is given only when one kind is named and the
    words name it by one folder that lies inside another ("data/orders").
    """
    said = set(WORD.findall(text.lower())) - STOP
    named = {}
    for r in db.execute(RESOURCES):
        folders = set()
        hit = _names(re.split(r"[._-]+", r["id"]), said)
        for glob in r["globs"] or []:
            parts = glob.strip("/").split("/")
            spots = [i for i, part in enumerate(parts) if WORD.findall(part.lower())]
            if not spots or not _names(WORD.findall(parts[spots[-1]].lower()), said):
                continue
            hit, last = True, spots[-1]
            if last > 0 and not any(c in "".join(parts[:last + 1]) for c in "*?["):
                folders.add("/".join(parts[:last + 1]))
        if hit:
            named[r["id"]] = folders
    folder = ""
    if len(named) == 1:
        (folders,) = named.values()
        folder = next(iter(folders)) if len(folders) == 1 else ""
    return sorted(named), folder


def _names(name_words, said):
    """Whether every word of a name is in `said`, as it is or as a plural ("orders" for "order" too)."""
    return bool(name_words) and all(
        w in said or w + "s" in said or w + "es" in said or (w.endswith("s") and w[:-1] in said) for w in name_words
    )


def rules_for(db: Db, text: str, scope: str, limit: int = 5) -> list[dict]:
    """Rule rows that fit the words and reach `scope`, best first.

    A rule is found by its own text, or through a kind it governs that the words
    find. A rule that does not apply in `scope` is dropped by the folder walk.
    """
    params = _params(text, limit)
    if params is None:
        return []
    _ready(db)
    return [dict(r) for r in db.execute(RULES, {**params, "scope": scope})]
