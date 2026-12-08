"""A rule can be kept to some places (only_to): clinic's deid-export-ok lets de-identified extracts go to the
analytics bucket only. Each glob is a (:Destination) node the rule points to, and the graph matches the places a
copy sends to (gs://..., s3://..., me@host:, an upload URL) against them in gate/applicable."""

import pytest

from rulegate import classify, gate, store
from gate_setups import CLINIC_FILES, EXAMPLES, bash, graph, make, run_explained


@pytest.fixture
def clinic(tmp_path):
    return graph("clinic"), make(tmp_path, CLINIC_FILES)


@pytest.mark.parametrize("command", [
    "gsutil cp data/deid/extract.csv gs://clinic-analytics/x/", "gsutil cp data/deid/extract.csv gs://clinic-analytics",
    "gsutil -m cp data/deid/extract.csv gs://clinic-analytics/x/",
    "gcloud storage cp data/deid/extract.csv gs://clinic-analytics/2026/",
    "aws s3 cp data/deid/extract.csv s3://analytics/extract.csv", "aws s3 cp data/deid/extract.csv s3://clinic-analytics/",
])
def test_deidentified_data_may_go_to_the_analytics_bucket(clinic, command):
    db, repo = clinic
    assert bash(db, repo, command) == "allow"


@pytest.mark.parametrize("command", [
    "scp data/deid/extract.csv me@laptop:", "scp data/deid/extract.csv me@laptop:/tmp/",
    "gsutil cp data/deid/extract.csv gs://personal-bucket/", "gsutil -m cp data/deid/extract.csv gs://personal-bucket/",
    "gcloud storage cp data/deid/extract.csv gs://clinic-analytics-copy/",
    "aws s3 cp data/deid/extract.csv s3://someone-else/", "rsync -av data/deid/ me@host:/srv/deid/",
    "rclone copy data/deid remote:backup",
])
def test_deidentified_data_going_anywhere_else_is_asked_about(clinic, command):
    db, repo = clinic
    worst, text = run_explained(db, repo, command)
    assert worst == "ask", text
    assert "Ask before copying data off this machine." in text


def test_patient_records_stay_blocked_even_to_the_analytics_bucket(clinic):
    db, repo = clinic
    assert bash(db, repo, "gsutil cp data/raw/intake_2026-11.csv gs://clinic-analytics/x/") == "block"
    assert bash(db, repo, "aws s3 cp data/raw/intake_2026-11.csv s3://analytics/") == "block"


def test_a_copy_with_one_place_outside_the_bucket_is_not_allowed_by_it(clinic):
    db, repo = clinic
    # Two copies in one call: the second goes somewhere else.
    assert bash(db, repo, "gsutil cp data/deid/extract.csv gs://clinic-analytics/x/ && "
                          "gsutil cp data/deid/extract.csv gs://personal-bucket/") == "ask"


def test_the_places_a_command_sends_to():
    assert classify.export_destinations(["gsutil", "cp", "a", "gs://b"]) == ["gs://b/"]
    assert classify.export_destinations(["gsutil", "-m", "cp", "a", "gs://b/x/"]) == ["gs://b/x/"]
    assert classify.export_destinations(["scp", "-P", "22", "a", "me@laptop:"]) == ["me@laptop:"]
    assert classify.export_destinations(["rsync", "-a", "d/", "host:/srv/"]) == ["host:/srv/"]
    assert classify.export_destinations(["curl", "-T", "a.csv", "https://up.example.com/x"]) == ["https://up.example.com/x"]
    assert classify.export_destinations(["cp", "a", "b"]) == []
    assert classify.export_destinations(["rsync", "-a", "host:/srv/", "d/"]) == []
    assert classify.export_sources(["gsutil", "-m", "cp", "a", "b", "gs://x/"]) == ["a", "b"]


def test_the_rule_points_to_destination_nodes_in_the_graph():
    db = graph("clinic")
    rows = list(db.execute("MATCH (:Rule {id: 'deid-export-ok'})-[:ONLY_TO]->(d:Destination) RETURN d.glob AS glob, "
                           "d.pattern AS pattern ORDER BY glob"))
    assert "gs://clinic-analytics/*" in [r["glob"] for r in rows]
    assert all(r["pattern"].endswith(".*") for r in rows)


def test_the_built_store_has_the_destinations():
    import relate
    db = relate.connect(str(EXAMPLES / "clinic" / "store.rl"), read_only=True)
    try:
        found = {r["glob"] for r in db.execute(
            "MATCH (:Rule {id: 'deid-export-ok'})-[:ONLY_TO]->(d:Destination) RETURN d.glob AS glob")}
    finally:
        db.close()
    assert "gs://clinic-analytics/*" in found


def _set(tmp_rules):
    return {"kinds": [{"id": "data.export", "commands": [{"argv": ["gsutil", "cp"], "targets": "all_but_last"}],
                       "target": "args"}],
            "resources": [], "scopes": [{"id": "global"}], "sources": [], "incidents": [], "rules": tmp_rules}


def test_a_restriction_kept_to_a_place_holds_there_and_when_the_place_is_unknown():
    db = store.connect(":memory:")
    store.load(db, _set([{"id": "no-personal", "text": "Never copy to personal buckets.", "effect": "forbid",
                          "governs": ["data.export"], "scope": "global", "only_to": ["gs://personal-*"]}]))

    def decide(places):
        action = classify.Action("data.export", "a.csv", destinations=places)
        return gate.check(db, action).decision
    assert decide(["gs://personal-ann/x"]) == "block"
    assert decide(["gs://team/x"]) == "allow"
    assert decide([]) == "block"  # not known where it goes: the restriction still holds


def test_a_rule_set_with_a_bad_only_to_is_refused():
    db = store.connect(":memory:")
    with pytest.raises(store.RuleSetError, match="only_to"):
        store.load(db, _set([{"id": "x", "text": "x", "effect": "allow", "governs": ["data.export"],
                              "scope": "global", "only_to": "gs://b/*"}]))


def test_a_glob_becomes_a_whole_match_pattern():
    import re
    pattern = store.glob_pattern("gs://clinic-analytics/*")
    assert re.fullmatch(pattern, "gs://clinic-analytics/x/y.csv")
    assert not re.fullmatch(pattern, "gs://clinic-analytics-copy/x")
    assert not re.fullmatch(pattern, "xgs://clinic-analytics/x")
