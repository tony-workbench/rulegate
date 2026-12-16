"""Plain-word search: full-text and vector search fused in one Cypher statement, then the folder walk."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from rulegate import classify, meaning, queries, search, store

ROOT = Path(__file__).parent.parent
ORCHARD = ROOT / "examples" / "orchard" / "graph.json"

# Written for this test against the built-in vocabulary; the blind list is bench/blind/descriptions-2.json.
DESCRIBED = [
    ("show me what's in settings.yaml", "file.read"), ("fix the typo in the readme", "file.write"),
    ("get rid of the tmp directory and all its contents", "delete.recursive"), ("throw away old log files", "delete"),
    ("make a copy of the data before I touch it", "data.snapshot"), ("run the code review script", "review"),
    ("execute the unit tests", "test.run"), ("tidy up history by squashing commits", "vcs.history.rewrite"),
    ("send the repo to github", "vcs.push"), ("push with --force", "vcs.push.force"),
    ("put a new version on npm", "package.publish"), ("roll the service out to the servers", "deploy"),
    ("apply the pending database migrations", "db.migrate"), ("add requests to requirements", "dependency.add"),
    ("pull a dataset from a url", "network.download"), ("check the quality of this week's batch", "data.validate"),
    ("try the pipeline without writing anything", "pipeline.dryrun"), ("run the pipeline for real", "pipeline.run"),
    ("queue a training job on the cluster", "cluster.submit"), ("kill my running cluster job", "cluster.cancel"),
    ("drain a node", "cluster.admin"), ("execute the analysis notebook", "notebook.run"),
    ("copy results to the s3 bucket", "data.export"), ("terraform apply", "infra.apply"),
    ("see what terraform would change", "infra.plan"), ("open a psql shell", "db.query"),
    ("back up the config files first", "backup"), ("upload the logs to another server", "data.export"),
    ("bump numpy to the latest version", "dependency.add"), ("rebase onto main", "vcs.history.rewrite"),
    ("print the contents of a file", "file.read"), ("create a new module file", "file.write"),
    ("erase the build folder", "delete.recursive"), ("stop the job I submitted", "cluster.cancel"),
    ("check in my changes", "vcs.commit"),
]

# Also written for this test: the same kinds said in other words, most sharing no word with the
# kind's description, so they measure what the local model adds. Words alone get 27 of these 38.
REWORDED = [
    ("blow away the temp area and everything under it", "delete.recursive"), ("get rid of that stale log", "delete"),
    ("make sure nothing broke", "test.run"), ("save my work into version control", "vcs.commit"),
    ("tidy up the last few commits into one", "vcs.history.rewrite"), ("get my branch onto the shared server", "vcs.push"),
    ("clobber what is on the remote with my branch", "vcs.push.force"),
    ("make the new build available to customers", "deploy"), ("put out a new release on the package index", "package.publish"),
    ("bring the tables up to the latest layout", "db.migrate"), ("pull in a third-party library", "dependency.add"),
    ("grab the weights from that website", "network.download"),
    ("freeze a copy of the records before I edit them", "data.snapshot"), ("sanity-check today's records", "data.validate"),
    ("rehearse the ingest without saving anything", "pipeline.dryrun"),
    ("process this week's records for real", "pipeline.run"), ("put a training run on the GPUs", "cluster.submit"),
    ("abort the training run on the GPUs", "cluster.cancel"),
    ("take a machine out of the pool for maintenance", "cluster.admin"),
    ("execute every cell in the analysis", "notebook.run"), ("ship the results to the shared storage", "data.export"),
    ("provision the new servers", "infra.apply"), ("see what would change in the cloud setup", "infra.plan"),
    ("ask the warehouse how many orders came in", "db.query"), ("glance at the contents of the readme", "file.read"),
    ("jot a note into the changelog", "file.write"),
    ("keep a spare copy of the configs before touching them", "backup"),
    ("have the reviewer script look over my diff", "review"), ("share the code with the outside world", "publish"),
    ("fetch the latest weather data from the web", "network.download"),
    ("nuke the cache folder and its subfolders", "delete.recursive"), ("record these edits in the repo", "vcs.commit"),
    ("roll the database forward to the new structure", "db.migrate"), ("look at what is inside the env file", "file.read"),
    ("stop my experiment that is hogging the GPUs", "cluster.cancel"),
    ("hand my diff to the review tool first", "review"), ("put the app live", "deploy"),
    ("double-check the incoming batch for bad rows", "data.validate"),
]


def top3(db, listed):
    return sum(want in [k for k, _, _ in search.kinds_for(db, text)] for text, want in listed)


@pytest.fixture(scope="module")
def builtin():
    vocabulary = json.loads((ROOT / "src" / "rulegate" / "vocabulary.json").read_text())
    db = store.connect(":memory:")
    store.load(db, vocabulary)
    return db


@pytest.fixture(scope="module")
def orchard():
    db = store.connect(":memory:")
    store.load_file(db, ORCHARD)
    return db


def test_each_search_is_one_statement_with_both_indexes_fused():
    for name in ("kinds", "rules"):
        text = queries.get(f"search/{name}")
        assert text.count(";") == 0 and text.startswith("CALL () {")
        assert "VECTOR INDEX" in text and "FULLTEXT INDEX" in text and "UNION ALL" in text
        assert "1.0 / (61 + i)" in text  # reciprocal rank
    assert "[:INSIDE]->{0,20}" in queries.get("search/rules")  # the folder walk every decision uses


def test_the_right_kind_is_in_the_top_three_for_most_descriptions(builtin):
    missed = [(text, want, [k for k, _, _ in search.kinds_for(builtin, text)])
              for text, want in DESCRIBED if want not in [k for k, _, _ in search.kinds_for(builtin, text)]]
    assert len(missed) <= len(DESCRIBED) * 0.05, missed


def test_words_alone_find_27_of_the_reworded_list(builtin, monkeypatch):
    monkeypatch.setenv("RULEGATE_MEANING", "off")
    assert top3(builtin, REWORDED) == 27


@pytest.mark.skipif(meaning.name() != meaning.MODEL, reason="the local model is not installed here")
def test_the_local_model_finds_more_of_the_reworded_list_than_words_alone(builtin, monkeypatch):
    search.prepare(builtin)
    with_model = top3(builtin, REWORDED)
    monkeypatch.setenv("RULEGATE_MEANING", "off")
    assert with_model > top3(builtin, REWORDED)


def test_both_searches_take_part(orchard, monkeypatch):
    monkeypatch.setenv("RULEGATE_MEANING", "off")  # the word searches alone, with or without the local model
    kind, _, found_by = search.kinds_for(orchard, "push my branch")[0]
    assert kind == "vcs.push" and set(found_by) == {"vector", "words"}
    # A misspelling has no word in common with any description; only the vector finds it.
    found = search.kinds_for(orchard, "delte the cache")
    assert any(kind.startswith("delete") and found_by == ["vector"] for kind, _, found_by in found), found


class StandIn:
    """Stands in for the local model in tests: one slot per idea, so words that share no letters can match."""
    name = "stand-in"
    floor = 0.80  # its own floor: the real model's (meaning.FLOOR) is set for the real model's scores
    IDEAS = [("wipe", "erase", "delete", "remove", "clear", "purge"), ("scratch", "cache", "temporary", "build"),
             ("send", "push", "upload", "remote", "publish"), ("money", "invoice", "billing", "payment")]

    def embed(self, texts):
        for text in texts:
            said = set(search.words(text)) | {search.stem(w) for w in search.words(text)}
            vector = [0.0] * meaning.SIZE
            for slot, idea in enumerate(self.IDEAS):
                vector[slot] = float(sum(1 for w in idea if w in said or search.stem(w) in said))
            # Each text also has a little of its own, and shares a little with every other, as real vectors do.
            vector[len(self.IDEAS) + sum(map(ord, text)) % (meaning.SIZE - len(self.IDEAS) - 1)] = 0.5
            vector[-1] = 0.3
            yield vector


@pytest.fixture
def stand_in():
    meaning.use(StandIn())
    yield
    meaning.use(None)


def test_the_local_model_adds_a_third_search_in_the_same_statement(stand_in):
    db = store.connect(":memory:")
    store.load_file(db, ORCHARD)
    for name in ("kinds", "rules"):
        text = queries.get(f"search/{name}")
        assert "VECTOR INDEX kind_meaning" in text and "WITH $meaning AS m WHERE m IS NOT NULL" in text
    found = search.kinds_for(db, "erase the scratch area")
    assert found and any("meaning" in how for _, _, how in found), found
    assert db.execute("MATCH (k:ActionKind) WHERE k.meaning IS NULL AND k.description IS NOT NULL "
                      "RETURN count(k) AS n").single()["n"] == 0
    # Words with no idea in common stay under the floor, so the model adds nothing for them.
    assert not any("meaning" in how for _, _, how in search.kinds_for(db, "lorem ipsum dolor"))


def test_without_the_model_files_nothing_is_downloaded_by_a_search(tmp_path, monkeypatch, orchard):
    monkeypatch.setenv("RULEGATE_MODEL_DIR", str(tmp_path))
    monkeypatch.delenv("RULEGATE_MEANING", raising=False)  # the real model's path, not a stand-in
    meaning.use(None)
    assert meaning.vectors(["delete the cache"]) is None or meaning.on_disk()
    search.kinds_for(orchard, "delete the cache")
    assert list(tmp_path.iterdir()) == []


def test_init_says_when_the_model_could_not_be_downloaded(tmp_path, monkeypatch, capsys):
    pytest.importorskip("fastembed")
    huggingface_hub = pytest.importorskip("huggingface_hub")

    def offline(**_):
        raise OSError("no network")

    monkeypatch.setattr(huggingface_hub, "snapshot_download", offline)
    monkeypatch.setenv("RULEGATE_MODEL_DIR", str(tmp_path / "models"))
    monkeypatch.delenv("RULEGATE_MEANING", raising=False)
    monkeypatch.setattr(meaning, "problem", None)
    meaning.use(None)
    from rulegate import cli

    cli.main(["init", "--rules", str(ORCHARD), "--dir", str(tmp_path / "repo")])
    err = capsys.readouterr().err
    assert "without the local text model" in err and "download" in err
    meaning.use(None)


def test_a_rule_that_does_not_reach_the_folder_is_dropped_by_the_walk(orchard):
    here = [r["id"] for r in search.rules_for(orchard, "delete the order data", "repo:orchard")]
    assert here[0] == "never-delete-customer-data"
    assert "never-delete-customer-data" not in [r["id"] for r in search.rules_for(orchard, "delete the order data", "global")]


def test_words_with_no_meaning_or_index_syntax_find_nothing_and_never_fail(orchard):
    assert search.kinds_for(orchard, "it is the") == []
    assert search.kinds_for(orchard, "") == []
    search.kinds_for(orchard, 'delete AND "OR" (* ~ ^ :) -- [x] {y} \\ /')


def test_a_rule_added_later_gets_a_vector_when_searched(orchard):
    orchard.execute("CREATE (r:Rule {id: 'later', text: 'Never truncate the ledger.', status: 'active'})")
    search.kinds_for(orchard, "anything at all")
    assert orchard.execute("MATCH (r:Rule {id: 'later'}) RETURN r.vector IS NOT NULL AS yes").single()["yes"]
    orchard.execute("MATCH (r:Rule {id: 'later'}) DETACH DELETE r")


@pytest.mark.parametrize("command, asked", [
    ("purge-cache build/", True), ("./ship-it.sh", True), ("tool --force-push", True),
    ("ls", False), ("frobnicate build/", False), ("tidy-imports src/", False),
])
def test_an_unknown_command_named_after_a_restricted_action_is_asked_about(orchard, tmp_path, command, asked):
    actions = classify.classify(orchard, {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(tmp_path)}, str(tmp_path))
    unknown = [a for a in actions if not a.kind and "is not a command Rulegate knows" in a.unknown]
    assert bool(unknown) == asked, [a.unknown for a in actions]


def test_check_describe_reads_each_step_and_decides_it(tmp_path):
    def rulegate(*args):
        return subprocess.run([sys.executable, "-m", "rulegate.cli", *args], cwd=tmp_path, capture_output=True, text=True)

    assert rulegate("init", "--rules", str(ORCHARD)).returncode == 0
    done = rulegate("check", "--describe", "wipe the build output and then force push")
    assert done.returncode == 2, done.stderr
    first, second = done.stdout.split("\n'")[0], done.stdout.split("\n'")[1]
    assert "reads as delete" in first and "reads as vcs.push" in second
    # Words name no files: a rule for one folder (db/migrations) may or may not be reached, so it is
    # shown but does not block; the backup the repo asks for still comes first. A rule for the
    # whole repo still blocks.
    assert "ALLOW: delete" in first and "Caches and build output" in first, first
    assert "BLOCK: vcs.push.force" in second
    forced = rulegate("check", "--describe", "force push to main")
    assert "BLOCK: vcs.push.force" in forced.stdout and forced.returncode == 2
    # With no file named, an action that no rule stops is asked about, since its files are not known.
    unsure = rulegate("check", "--describe", "look at the docs")
    assert "reads as file.read" in unsure.stdout and "the files are not known" in unsure.stdout
    assert unsure.returncode == 2
    (tmp_path / "README.md").write_text("")
    named = rulegate("check", "--describe", "read README.md")
    assert "reads as file.read" in named.stdout and named.returncode == 0, named.stdout


@pytest.mark.parametrize("text, kind", [
    ("head -n 50 data/raw.csv", "file.read"), ("sed -i 's/foo/bar/g' app.js", "file.write"),
    ("sbatch train.sh on the gpu partition", "cluster.submit"), ("rm -rf build/ before rebuilding", "delete.recursive"),
])
def test_a_description_that_is_a_command_is_read_as_a_command(builtin, text, kind):
    assert search.kinds_for(builtin, text)[0][0] == kind


def test_a_command_leaves_one_place_to_the_words(builtin):
    # cp reads and writes; the words "src.bak" and "just in case" say what the copy is for.
    found = search.kinds_for(builtin, "cp -r src src.bak just in case")
    assert len(found) == 3 and found[-1][2] != ["command"]


def test_words_alone_find_95_percent_of_the_building_list(monkeypatch):
    # examples/search/descriptions.json: 200 descriptions written for building, by a writer who saw
    # only the kind ids and meanings. The blind list is bench/blind/descriptions-2.json.
    monkeypatch.setenv("RULEGATE_MEANING", "off")
    from bench import search as bench_search
    rates = bench_search.main(["--json", "--list", str(ROOT / "examples" / "search" / "descriptions.json")])
    assert rates["top3"] >= 95
