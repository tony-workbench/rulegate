"""Write each example rule set as a Relate single-file store that anyone can open and query.

    python scripts/build_stores.py        # examples/orchard/store.rl and examples/clinic/store.rl

The stores are made from examples/<set>/graph.json with the same load statements
`rulegate init` uses. tests/test_stores.py checks that each one still holds what its
graph.json says, so run this again after changing a graph.json.

The local text model's vectors are made where the model is installed. Where it is not (the
cloud, where its download is refused), a node whose text has not changed keeps the vector the
store already had, so a rebuild there never drops them; a node with new text is named, and the
stores must then be built again where the model is (step 1 of scripts/run_on_mac.sh).

It also writes examples/orchard/store-markdown/, the orchard rule graph as one markdown note per
node, to read on GitHub with nothing installed. `relate clone --to-snapshot-format markdown` makes
it from a store loaded from graph.json without the search vectors. Relate names each note after a
`name` property (else another text property, which several nodes share), so the copy gives every
node a `name` equal to its id. Only the notes are kept: not the engine files, nor log.md, which
carries the day it was built. Relate's root index.md uses [[wikilinks]], which do not click on
GitHub, so it is replaced by one with plain links to every note, grouped by label. This step
needs the `relate` command.
"""

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import relate

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from rulegate import search, store  # noqa: E402


TEXTS = "MATCH (n) WHERE n:Rule OR n:ActionKind RETURN labels(n)[0] AS label, n.id AS id, coalesce(n.text, n.description) AS text"


def kept_vectors(path):
    """{(label, id, text): model vector} from the store already at `path`, if any."""
    if not path.exists():
        return {}
    db = relate.connect(str(path), read_only=True)
    found = {(r["label"], r["id"], r["text"]): r["meaning"] for r in db.execute(
        "MATCH (n) WHERE (n:Rule OR n:ActionKind) AND n.meaning IS NOT NULL "
        "RETURN labels(n)[0] AS label, n.id AS id, coalesce(n.text, n.description) AS text, n.meaning AS meaning")}
    db.close()
    return found


def build(folder):
    path = folder / "store.rl"
    kept = kept_vectors(path)
    path.unlink(missing_ok=True)
    db = store.connect(path)
    store.load_file(db, folder / "graph.json")
    search.prepare(db, fetch=True)  # the search indexes and vectors, so the store answers plain-word search as it is
    missing = []
    for row in db.execute(TEXTS + ", n.meaning IS NULL AS none").fetchall():
        if not row["none"]:
            continue
        vector = kept.get((row["label"], row["id"], row["text"]))
        if vector is None:
            missing.append(row["id"])
            continue
        db.execute(f"MATCH (n:{row['label']} {{id: $id}}) SET n.meaning = $v", {"id": row["id"], "v": vector})
    db.close()
    if missing:
        print(f"{path.relative_to(ROOT)}: no model vector for {len(missing)} node(s) with new text "
              f"({', '.join(missing[:5])}{'...' if len(missing) > 5 else ''}); build the stores again where the model is installed")
    return path, missing


MARKDOWN = ROOT / "examples" / "orchard" / "store-markdown"
# The text that reads best as a note's body; every other property stays in the note's front matter.
BODY = "Rule=text;Incident=text;ActionKind=description"


def markdown_copy(graph_json, out):
    """Write the rule graph in `graph_json` to the folder `out` as markdown notes, one per node."""
    with tempfile.TemporaryDirectory() as work:
        db = store.connect(str(Path(work) / "graph"))
        store.load_file(db, graph_json)
        db.execute("MATCH (n) SET n.name = n.id")
        db.close()
        subprocess.run(
            ["relate", "clone", str(Path(work) / "graph"), str(Path(work) / "markdown"),
             "--to-snapshot-format", "markdown", "--markdown-body-properties", BODY],
            check=True, capture_output=True, env={**os.environ, "RELATE_TELEMETRY": "off"})
        shutil.rmtree(out, ignore_errors=True)
        for note in sorted((Path(work) / "markdown").rglob("*.md")):
            name = note.relative_to(Path(work) / "markdown")
            if name != Path("log.md"):
                (out / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(note, out / name)
    write_index(out)


def write_index(out):
    """Replace the root index.md, whose [[wikilinks]] do not click on GitHub, with plain links to every note."""
    lines = ["# Orchard rule graph", "",
             "One note per node, written by `relate clone --to-snapshot-format markdown`; each note's links are in its front matter.", ""]
    for label in sorted(p.name for p in out.iterdir() if p.is_dir()):
        notes = sorted((p for p in (out / label).rglob("*.md") if p.name != "index.md"), key=lambda p: p.relative_to(out / label).with_suffix("").as_posix())
        lines += [f"## {label} ({len(notes)})", ""]
        for note in notes:
            name = note.relative_to(out / label).with_suffix("").as_posix()
            body = note.read_text().split("\n---\n", 1)[-1].strip().splitlines()
            said = f": {body[0]}" if body and not note.read_text().startswith(body[0]) else ""
            lines.append(f"- [{name}]({note.relative_to(out).as_posix()}){said}")
        lines.append("")
    (out / "index.md").write_text("\n".join(lines))


def main():
    short = 0
    for folder in sorted((ROOT / "examples").iterdir()):
        if (folder / "graph.json").exists():
            path, missing = build(folder)
            short += len(missing)
            print(f"Wrote {path.relative_to(ROOT)} ({path.stat().st_size // 1024} KB)")
    if shutil.which("relate"):
        markdown_copy(ROOT / "examples" / "orchard" / "graph.json", MARKDOWN)
        print(f"Wrote {MARKDOWN.relative_to(ROOT)}/ ({sum(1 for _ in MARKDOWN.rglob('*.md'))} notes)")
    else:
        print(f"Skipped {MARKDOWN.relative_to(ROOT)}/: it needs the relate command")
    return 1 if short else 0


if __name__ == "__main__":
    sys.exit(main())
