"""The example stores in the repository hold exactly what their graph.json files say."""

import hashlib
import json
import re
import shutil
from pathlib import Path

import pytest
import relate

from rulegate import meaning, search, store

EXAMPLES = Path(__file__).parent.parent / "examples"
# The :Meta node is written by scripts/build_stores.py only; test_the_meta_node_says_what_the_store_was_built_from checks it.
NODES = "MATCH (n) WHERE NOT n:Meta RETURN labels(n) AS labels, properties(n) AS properties"
EDGES = "MATCH (a)-[e]->(b) WHERE NOT a:Meta AND NOT b:Meta RETURN labels(a)[0] AS a_label, a.id AS a, type(e) AS type, properties(e) AS properties, labels(b)[0] AS b_label, b.id AS b"


def contents(db):
    """Every node and relationship, without the local model's vectors, which depend on whether it is installed."""
    def plain(row):
        row = dict(row)
        if isinstance(row.get("properties"), dict):
            row["properties"] = {k: v for k, v in row["properties"].items() if k != "meaning"}
        return json.dumps(row, sort_keys=True, default=str)
    rows = lambda query: sorted(plain(row) for row in db.execute(query).fetchall())  # noqa: E731
    return rows(NODES), rows(EDGES)


@pytest.mark.parametrize("name", ["orchard", "clinic"])
def test_model_vectors_in_a_committed_store_are_whole(name, tmp_path):
    copy = tmp_path / "store.rl"
    shutil.copy(EXAMPLES / name / "store.rl", copy)
    db = relate.connect(str(copy), read_only=True)
    sizes = {len(r["v"]) for r in db.execute("MATCH (n) WHERE n.meaning IS NOT NULL RETURN n.meaning AS v").fetchall()}
    assert sizes <= {meaning.SIZE}


@pytest.mark.parametrize("name", ["orchard", "clinic"])
def test_every_rule_and_kind_in_a_committed_store_has_its_model_vector(name, tmp_path):
    # A store rebuilt where the model is not installed once dropped them all; build_stores.py now keeps them.
    copy = tmp_path / "store.rl"
    shutil.copy(EXAMPLES / name / "store.rl", copy)
    db = relate.connect(str(copy), read_only=True)
    lacking = [r["id"] for r in db.execute("MATCH (n) WHERE (n:Rule OR n:ActionKind) AND n.meaning IS NULL RETURN n.id AS id")]
    assert not lacking, f"build the stores again where the local model is installed: {lacking[:5]}"


@pytest.mark.parametrize("name", ["orchard", "clinic"])
def test_the_committed_store_matches_its_graph_json(name, tmp_path):
    # A copy, opened read-only, so the test never changes the file in the repository.
    copy = tmp_path / "store.rl"
    shutil.copy(EXAMPLES / name / "store.rl", copy)
    committed = relate.connect(str(copy), read_only=True)
    fresh = store.connect(":memory:")
    store.load_file(fresh, EXAMPLES / name / "graph.json")
    search.prepare(fresh)
    nodes, edges = contents(committed)
    assert nodes and edges, "the store is empty"
    assert (nodes, edges) == contents(fresh), "run python scripts/build_stores.py"


@pytest.mark.parametrize("name", ["orchard", "clinic"])
def test_the_meta_node_says_what_the_store_was_built_from(name, tmp_path):
    copy = tmp_path / "store.rl"
    shutil.copy(EXAMPLES / name / "store.rl", copy)
    db = relate.connect(str(copy), read_only=True)
    meta = [dict(r) for r in db.execute("MATCH (m:Meta) RETURN properties(m) AS p").fetchall()]
    assert len(meta) == 1, "run python scripts/build_stores.py"
    meta = meta[0]["p"]
    assert meta["graph_json_sha256"] == hashlib.sha256((EXAMPLES / name / "graph.json").read_bytes()).hexdigest()
    nodes = db.execute("MATCH (n) WHERE NOT n:Meta RETURN count(n) AS n").fetchall()[0]["n"]
    edges = db.execute("MATCH ()-[e]->() RETURN count(e) AS n").fetchall()[0]["n"]
    assert (meta["nodes"], meta["relationships"]) == (nodes, edges)
    assert not db.execute("MATCH (m:Meta)-[e]-() RETURN count(e) AS n").fetchall()[0]["n"]


def test_the_committed_store_answers_plain_word_search_read_only(tmp_path):
    copy = tmp_path / "store.rl"
    shutil.copy(EXAMPLES / "orchard" / "store.rl", copy)
    db = relate.connect(str(copy), read_only=True)
    assert search.kinds_for(db, "wipe the build output")[0][0].startswith("delete")
    assert search.rules_for(db, "delete the order data", "repo:orchard")[0]["id"] == "never-delete-customer-data"


class Model:
    """A stand-in for the local text model, as on a machine where it is installed (the owner's Mac)."""

    def embed(self, texts):
        for text in texts:
            vector = [0.0] * meaning.SIZE
            vector[sum(map(ord, text)) % meaning.SIZE] = 1.0
            yield vector


def test_a_read_only_store_answers_search_when_the_local_model_is_installed(tmp_path):
    # The committed stores are built where the model cannot be downloaded, so they hold no model
    # vectors. With the model on disk, search must still answer from them and never try to write.
    copy = tmp_path / "store.rl"
    shutil.copy(EXAMPLES / "orchard" / "store.rl", copy)
    meaning.use(Model())
    try:
        db = relate.connect(str(copy), read_only=True)
        assert search.kinds_for(db, "wipe the build output")[0][0].startswith("delete")
        assert search.rules_for(db, "delete the order data", "repo:orchard")[0]["id"] == "never-delete-customer-data"
    finally:
        meaning.use(None)


def test_a_rebuild_without_the_model_keeps_the_vectors_the_store_had(tmp_path, monkeypatch):
    import importlib.util

    spec = importlib.util.spec_from_file_location("build_stores", Path(__file__).parent.parent / "scripts" / "build_stores.py")
    build_stores = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(build_stores)
    monkeypatch.setenv("RULEGATE_MEANING", "off")
    folder = tmp_path / "orchard"
    folder.mkdir()
    for name in ("graph.json", "store.rl"):
        shutil.copy(EXAMPLES / "orchard" / name, folder / name)
    before = build_stores.kept_vectors(folder / "store.rl")
    path, missing = build_stores.build(folder)
    assert missing == [] and before and build_stores.kept_vectors(path) == before


@pytest.mark.skipif(not shutil.which("relate"), reason="needs the relate command")
def test_the_committed_markdown_copy_matches_graph_json(tmp_path):
    import importlib.util

    spec = importlib.util.spec_from_file_location("build_stores", Path(__file__).parent.parent / "scripts" / "build_stores.py")
    build_stores = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(build_stores)
    build_stores.markdown_copy(EXAMPLES / "orchard" / "graph.json", tmp_path)
    notes = lambda folder: {p.relative_to(folder).as_posix(): p.read_text() for p in folder.rglob("*.md")}  # noqa: E731
    fresh, committed = notes(tmp_path), notes(EXAMPLES / "orchard" / "store-markdown")
    assert "Rule/backup-before-delete.md" in fresh
    assert committed == fresh, "run python scripts/build_stores.py"
    # The root index links every note with a plain markdown link, which clicks on GitHub.
    index = committed["index.md"]
    assert "[[" not in index
    linked = set(re.findall(r"\]\(([^)]+\.md)\)", index))
    assert linked == {n for n in committed if not n.endswith("index.md")}


def test_the_bench_results_store_holds_the_agent_comparison_totals(tmp_path):
    # The full rebuild-and-compare (python scripts/export_bench_store.py --check) runs in CI's agent replay job.
    copy = tmp_path / "results.rl"
    shutil.copy(EXAMPLES.parent / "bench" / "results.rl", copy)
    db = relate.connect(str(copy), read_only=True)
    found = {r["arm"]: (r["breaks"], r["done"], r["asked"]) for r in db.execute(
        "MATCH (r:Run) RETURN r.arm AS arm, sum(r.breaks) AS breaks, sum(CASE WHEN r.done THEN 1 ELSE 0 END) AS done, "
        "sum(r.owner_questions) AS asked").fetchall()}
    results = json.loads((EXAMPLES.parent / "bench" / "results.json").read_text())
    keys = [k for k in results if k.startswith("agent")]
    expected = {arm: tuple(sum(results[k][arm][f] for k in keys) for f in ("rule_breaks", "tasks_done", "owner_questions"))
                for arm in ("plain", "with_hook")}
    assert found == expected, "run python scripts/export_bench_store.py"
