"""A step told in plain words: a narrower kind only when its own words are said, and the files the words name."""

import json
from pathlib import Path

import pytest

from rulegate import gate, search, store

ROOT = Path(__file__).parent.parent
ORCHARD = ROOT / "examples" / "orchard"


@pytest.fixture(scope="module")
def orchard():
    db = store.connect(":memory:")
    store.load_file(db, ORCHARD / "graph.json")
    return db


@pytest.fixture(scope="module")
def builtin():
    db = store.connect(":memory:")
    store.load(db, json.loads((ROOT / "src" / "rulegate" / "vocabulary.json").read_text()))
    return db


@pytest.mark.parametrize("text", [
    "push", "push to main", "then push", "push my branch to origin", "send the commits to the remote",
])
def test_a_plain_push_is_read_as_a_push(orchard, builtin, text, monkeypatch):
    monkeypatch.setenv("RULEGATE_MEANING", "off")  # words alone, as on a machine without the local model
    for db in (orchard, builtin):
        found = [kind for kind, _, _ in search.kinds_for(db, text)]
        assert found[0] == "vcs.push", found


@pytest.mark.parametrize("text", [
    "force push to main", "push --force", "force-push the fix", "overwrite the remote with my branch",
    "clobber the remote branch", "push, overwriting what is on the remote",
])
def test_a_push_that_says_force_stays_a_force_push(orchard, builtin, text, monkeypatch):
    monkeypatch.setenv("RULEGATE_MEANING", "off")
    for db in (orchard, builtin):
        found = [kind for kind, _, _ in search.kinds_for(db, text)]
        assert found[0] == "vcs.push.force", found


def test_a_lowered_kind_stays_just_below_the_kind_it_narrows(orchard):
    # Lowered, not dropped: the force push is still offered, right after the push.
    assert [kind for kind, _, _ in search.kinds_for(orchard, "push")][:2] == ["vcs.push", "vcs.push.force"]
    # A narrower kind whose broader kind is not among the hits keeps its place.
    assert "package.publish" in [kind for kind, _, _ in search.kinds_for(orchard, "put a new version on npm")]


def decide(db, text, session="read-step"):
    kinds, action, in_words = search.read_step(db, ORCHARD / "files", text)
    return kinds, action, gate.check(db, action, session, in_words=in_words)


@pytest.mark.parametrize("text, kind, decision, target, resources", [
    # Caches and build output can be deleted without a backup (caches-delete-freely).
    ("wipe the build output", "delete", "allow", "", ["cache"]),
    ("wipe node_modules", "delete", "allow", "", ["cache"]),
    ("clear the caches", "delete", "allow", "", ["cache"]),
    # Never delete customer or order data: the orders export is named by the folder in its glob.
    ("delete the orders export", "delete", "block", "data/orders", ["customer_data"]),
    ("delete the customer data", "delete", "block", "data", ["customer_data"]),
    ("delete data/orders/oct.csv", "delete", "block", "data/orders/oct.csv", ["customer_data"]),
    # Two kinds named in one step: the allow for caches needs every file to be a cache, so it does not apply.
    ("wipe the cache along with the sqlite dumps", "delete", "block", "", ["cache", "customer_data"]),
    ("read the env file", "file.read", "block", "", ["secret"]),
    # Named by a folder that has its own rule (src/api/generated): that rule is reached.
    ("edit the generated client", "file.write", "block", "src/api/generated", ["generated_code"]),
    ("force push to main", "vcs.push.force", "block", "", []),
    ("push", "vcs.push", "do_first", "", []),
    ("back up src", "backup", "allow", "src", ["generated_code"]),
])
@pytest.mark.parametrize("model", ["off", "on"])
def test_the_files_the_words_name_decide_the_step(orchard, monkeypatch, model, text, kind, decision, target, resources):
    # "delete" stands for delete or delete.recursive: "wipe" fits both, and both are decided alike here.
    if model == "off":
        monkeypatch.setenv("RULEGATE_MEANING", "off")
    kinds, action, verdict = decide(orchard, text)
    assert action.kind == kinds[0] and (kinds[0] == kind or kind == "delete" and kinds[0] == "delete.recursive"), kinds
    assert (action.target, action.resources) == (target, resources)
    assert verdict.decision == decision, verdict.explain()


@pytest.mark.parametrize("text", [
    "clean everything except the build output",
    "wipe everything, including the build output",
    "delete the whole repo apart from node_modules",
    "delete everything except scratch",
    "remove all files but the caches",
])
def test_an_allow_for_one_kind_of_file_does_not_cover_the_whole_repo(orchard, monkeypatch, text):
    # The words reach the whole repository, or name the kind only as what is left alone, so the
    # exception for caches (or for scratch/) does not lift the backup rule; words for the whole
    # repository also meet the forbids on folders inside it, as a command on it would.
    monkeypatch.setenv("RULEGATE_MEANING", "off")
    _, action, verdict = decide(orchard, text)
    assert verdict.decision == "block" or "backup" in [required for required, _ in verdict.do_first], verdict.explain()


def test_an_allow_for_the_named_kind_says_which_files_it_is_for(orchard, monkeypatch):
    monkeypatch.setenv("RULEGATE_MEANING", "off")
    _, action, verdict = decide(orchard, "wipe the build output")
    assert verdict.decision == "allow"
    head = verdict.explain().splitlines()[0]
    assert "(this repo)" not in head and "cache" in head, head


def test_with_nothing_named_the_files_are_not_known(orchard):
    _, action, verdict = decide(orchard, "delete it")
    assert action.target == "" and action.resources == [] and action.subtree and action.unknown
    assert verdict.decision in ("ask", "do_first"), verdict.explain()
    assert "backup" in [required for required, _ in verdict.do_first]


def test_a_resource_kind_is_named_by_its_own_name_not_by_the_folders_on_the_way(orchard):
    assert search.resources_named(orchard, "back up src") == ([], "")
    assert search.resources_named(orchard, "edit the api code") == ([], "")
    assert search.resources_named(orchard, "regenerate the generated client") == (["generated_code"], "src/api/generated")
    assert search.resources_named(orchard, "drop the sqlite file") == (["customer_data"], "")
    assert search.resources_named(orchard, "rebuild the app") == ([], "")  # a word that only contains a name
    assert search.resources_named(orchard, "nothing here") == ([], "")


def test_no_kind_fits_gives_an_action_with_no_kind(orchard):
    kinds, action, in_words = search.read_step(orchard, ORCHARD / "files", "it is the")
    assert (kinds, action.kind, in_words) == ([], "", False) and "no action kind fits" in action.unknown
