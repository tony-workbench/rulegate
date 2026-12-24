"""Rule files are read into a graph. The recorded model replies replay with no key."""

import json
from pathlib import Path

import pytest

from rulegate import cli, llm, reader, store
from test_scenarios import call_for, make_repo

EXAMPLES = Path(__file__).parent.parent / "examples"
SETS = ["orchard", "clinic"]


def read_example(name, **kwargs):
    files = EXAMPLES / name / "files"
    vocabulary = json.loads((EXAMPLES / name / "vocabulary.json").read_text())
    replay = llm.Recorder(EXAMPLES / name / "recordings" / "read.json", "replay")
    paths = reader.discover(files, files / "home")
    return reader.read(paths, vocabulary, replay, files, files / "home", name, **kwargs)


@pytest.mark.parametrize("name", SETS)
def test_replayed_reading_decides_like_the_hand_written_graph(name, tmp_path):
    rule_set, _, problems = read_example(name)
    assert not problems, problems
    db = store.connect(":memory:")
    store.load(db, rule_set)
    sessions = json.loads((EXAMPLES / name / "scenarios.json").read_text())["sessions"]
    right = total = 0
    misses = []
    for session in sessions:
        repo = make_repo(EXAMPLES / name, tmp_path / session["name"].replace(" ", "-"))
        for step in session["steps"]:
            _, verdicts = cli.simulate(db, call_for(step, repo), repo, session["name"])
            total += 1
            if [v.decision for v in verdicts] == step["expect"]:
                right += 1
            else:
                misses.append(f"{session['name']}: {step.get('command') or step.get('path')}")
    assert right / total >= 0.95, f"{right}/{total} steps right; misses: {misses}"


@pytest.mark.parametrize("name", SETS)
def test_every_rule_line_in_the_files_is_in_the_hand_written_graph(name):
    """The files and graph.json say the same rules, line for line (the drift check finds nothing)."""
    graph = json.loads((EXAMPLES / name / "graph.json").read_text())
    files = {s["id"]: s["file"] for s in graph["sources"]}
    rows = [
        {"id": r["id"], "text": r["text"], "file": files[r["source"]], "line": r["line"]}
        for r in graph["rules"] if r.get("status") != "retired"
    ]
    root = EXAMPLES / name / "files"
    assert reader.drift(rows, root, root / "home") == []


@pytest.mark.parametrize("name", SETS)
def test_vocabulary_matches_the_graph(name):
    graph = json.loads((EXAMPLES / name / "graph.json").read_text())
    vocabulary = json.loads((EXAMPLES / name / "vocabulary.json").read_text())
    assert vocabulary == {"kinds": graph["kinds"], "resources": graph["resources"]}


def test_this_repositorys_rules_carry_its_vocabulary_so_init_loads_them():
    # rulegate init --rules docs/self/graph.json needs the kinds in the file (scripts/self_rules.py).
    self_dir = EXAMPLES.parent / "docs" / "self"
    graph = json.loads((self_dir / "graph.json").read_text())
    vocabulary = json.loads((self_dir / "vocabulary.json").read_text())
    assert vocabulary == {"kinds": graph["kinds"], "resources": graph["resources"]}


def test_drift_finds_a_changed_line_and_a_new_one(tmp_path):
    (tmp_path / "AGENTS.md").write_text("- Never force push.\n- Ask before deploying.\n")
    rows = [{"id": "no-force", "text": "Never force push to main.", "file": "AGENTS.md", "line": 1}]
    found = reader.drift(rows, tmp_path)
    assert [f["where"] for f in found] == ["AGENTS.md:1", "AGENTS.md:2"]


# The assembly code, with small replies written for these tests (not model output).

VOCABULARY = {
    "kinds": [
        {"id": "delete", "description": "delete files", "commands": [{"argv": ["rm"]}], "target": "args"},
        {"id": "backup", "description": "back up files", "commands": [{"argv": ["./backup.sh"]}], "target": "args"},
        {"id": "vcs.push", "description": "push commits", "commands": [{"argv": ["git", "push"]}]},
    ],
    "resources": [{"id": "cache", "globs": ["build", "build/*"]}],
}


def fake(reply):
    calls = []

    def complete(system, prompt):
        calls.append(prompt)
        return json.dumps(reply)

    complete.calls = calls
    return complete


def write(root, name, text):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def test_links_scopes_and_incidents_are_built_from_file_and_line(tmp_path):
    a = write(tmp_path, "AGENTS.md", "# Rules\n\n- Back up before deleting.\n  - Since 2026-09-01. A file was lost.\n- Build output can be deleted freely.\n")
    b = write(tmp_path, "src/gen/AGENTS.md", "- Never delete here.\n")
    reply = {"rules": [
        {"file": "AGENTS.md", "line": 3, "text": "Back up before deleting.", "id": "backup-first", "effect": "require_first",
         "governs": ["delete"], "requires": ["backup"], "scope": "repo",
         "because": {"text": "A file was lost.", "on": "2026-09-01"}},
        {"file": "AGENTS.md", "line": 5, "text": "Build output can be deleted freely.", "id": "build-ok", "effect": "allow",
         "governs": ["delete"], "only_for": ["cache"], "scope": "repo", "exception_to": [{"file": "AGENTS.md", "line": 3}]},
        {"file": "src/gen/AGENTS.md", "line": 1, "text": "Never delete here.", "id": "backup-first", "effect": "forbid",
         "governs": ["delete", "teleport"], "scope": "src/gen", "because": {"text": "A file was lost.", "on": "2026-09-01"}},
    ]}
    rule_set, proposals, problems = reader.read([a, b], VOCABULARY, fake(reply), tmp_path, name="demo")
    rules = {r["id"]: r for r in rule_set["rules"]}
    assert set(rules) == {"backup-first", "build-ok", "backup-first-2"}
    assert rules["build-ok"]["exception_to"] == ["backup-first"]
    assert rules["backup-first-2"]["scope"] == "path:src/gen" and rules["backup-first-2"]["governs"] == ["delete"]
    assert {s["id"]: s.get("parent") for s in rule_set["scopes"]} == {"global": None, "repo:demo": "global", "path:src/gen": "repo:demo"}
    assert len(rule_set["incidents"]) == 1 and rules["backup-first"]["created"] == "2026-09-01"
    assert problems == ["src/gen/AGENTS.md:1: unknown kind 'teleport' in governs; dropped."]
    db = store.connect(":memory:")
    store.load(db, rule_set)
    assert db.execute("MATCH (:Rule)-[:EXCEPTION_TO]->(r:Rule) RETURN r.id AS id").single()["id"] == "backup-first"


def test_an_implied_replacement_is_only_proposed_until_accepted(tmp_path):
    a = write(tmp_path, "AGENTS.md", "- Ask before pushing. (2026-01-01)\n- Push when you like. (2026-03-01)\n")
    reply = {"rules": [
        {"file": "AGENTS.md", "line": 1, "text": "Ask before pushing.", "id": "ask-push", "effect": "ask_first", "governs": ["vcs.push"], "scope": "repo"},
        {"file": "AGENTS.md", "line": 2, "text": "Push when you like.", "id": "push-ok", "effect": "allow", "governs": ["vcs.push"], "scope": "repo",
         "maybe_replaces": [{"file": "AGENTS.md", "line": 1}]},
    ]}
    rule_set, proposals, _ = reader.read([a], VOCABULARY, fake(reply), tmp_path)
    assert proposals == [{"rule": "push-ok", "replaces": "ask-push"}]
    assert "supersedes" not in next(r for r in rule_set["rules"] if r["id"] == "push-ok")
    rule_set, _, _ = reader.read([a], VOCABULARY, fake(reply), tmp_path, accept=True)
    assert next(r for r in rule_set["rules"] if r["id"] == "push-ok")["supersedes"] == ["ask-push"]


def test_a_replaced_rule_no_longer_written_becomes_a_retired_rule(tmp_path):
    a = write(tmp_path, "AGENTS.md", "- Run the tests before pushing.\n  - In place of the old \"never push\".\n")
    reply = {"rules": [{"file": "AGENTS.md", "line": 1, "text": "Run the tests before pushing.", "id": "test-first",
                        "effect": "require_first", "governs": ["vcs.push"], "requires": ["backup"], "scope": "repo",
                        "replaces": [{"text": "Never push.", "effect": "forbid"}]}]}
    rule_set, _, problems = reader.read([a], VOCABULARY, fake(reply), tmp_path)
    old = next(r for r in rule_set["rules"] if r.get("status") == "retired")
    assert old["text"] == "Never push." and rule_set["rules"][0]["supersedes"] == [old["id"]] and not problems


def test_wrong_lines_and_missed_rules_are_reported_not_trusted(tmp_path):
    a = write(tmp_path, "AGENTS.md", "- Never push.\n- Never delete.\n")
    reply = {"rules": [
        {"file": "AGENTS.md", "line": 1, "text": "Always push.", "id": "x", "effect": "forbid", "governs": ["vcs.push"]},
        {"file": "AGENTS.md", "line": 7, "text": "Made up.", "id": "y", "effect": "forbid", "governs": ["delete"]},
    ]}
    rule_set, _, problems = reader.read([a], VOCABULARY, fake(reply), tmp_path)
    assert [r["text"] for r in rule_set["rules"]] == ["Never push."]
    assert len(problems) == 3  # the changed text, the made-up line, and line 2 not read


def test_a_rule_file_with_no_rules_reads_as_no_rules_without_a_model_call(tmp_path):
    a = write(tmp_path, "AGENTS.md", "# Notes\n\nWe like tidy code.\n")
    complete = fake({"rules": []})
    rule_set, _, problems = reader.read([a], VOCABULARY, complete, tmp_path)
    assert rule_set["rules"] == [] and complete.calls == [] and problems
    db = store.connect(":memory:")
    store.load(db, rule_set)
    worst, _ = cli.simulate(db, {"tool_name": "Bash", "tool_input": {"command": "rm -rf src"}, "cwd": str(tmp_path)}, tmp_path, "s")
    assert worst == "ask"


def test_discover_finds_nested_and_home_files(tmp_path):
    for name in ["AGENTS.md", "db/AGENTS.md", ".agent/memory.md", "node_modules/x/AGENTS.md", "home/.agent/INSTRUCTIONS.md", "README.md"]:
        write(tmp_path, name, "- x\n")
    found = [reader.display_name(p, tmp_path, tmp_path / "home") for p in reader.discover(tmp_path, tmp_path / "home")]
    assert found == ["AGENTS.md", ".agent/memory.md", "db/AGENTS.md", "~/.agent/INSTRUCTIONS.md"]


def test_a_recording_replays_with_no_key_and_refuses_a_changed_prompt(tmp_path, monkeypatch):
    for name in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("RULEGATE_PROVIDER", "gemini")
    monkeypatch.setenv("RULEGATE_MODEL", "test-model")
    path = tmp_path / "read.json"
    llm.Recorder(path, "record", complete_fn=lambda system, prompt: "{\"rules\": []}")("sys", "prompt")
    saved = json.loads(path.read_text())
    assert saved["model"] == "test-model" and set(saved) == {"provider", "model", "prompt_sha256", "reply"}
    assert llm.Recorder(path, "replay")("sys", "prompt") == "{\"rules\": []}"
    with pytest.raises(llm.ModelError, match="different prompt"):
        llm.Recorder(path, "replay")("sys", "another prompt")
    with pytest.raises(llm.ModelError, match="No key"):
        llm.complete("sys", "prompt", "gemini", "test-model")


def test_the_key_never_reaches_an_error_message(monkeypatch):
    secret = "sk-test-not-a-real-key-12345"
    monkeypatch.setenv("ANTHROPIC_API_KEY", secret)

    def refuse(request, timeout):
        import urllib.error
        raise urllib.error.HTTPError(request.full_url, 401, "no", {}, __import__("io").BytesIO(b'{"error": "bad key"}'))

    monkeypatch.setattr(llm, "_open", refuse)
    with pytest.raises(llm.ModelError) as error:
        llm.complete("sys", "prompt", "anthropic", "some-model")
    assert secret not in str(error.value)


def test_a_rule_given_a_wider_scope_than_its_folder_is_shown_for_checking(tmp_path):
    a = write(tmp_path, "src/gen/AGENTS.md", "- Never delete.\n- Never push.\n")
    b = write(tmp_path, "AGENTS.md", "- Never deploy.\n")
    reply = {"rules": [
        {"file": "src/gen/AGENTS.md", "line": 1, "text": "Never delete.", "id": "a", "effect": "forbid", "governs": ["delete"], "scope": "src/gen/old"},
        {"file": "src/gen/AGENTS.md", "line": 2, "text": "Never push.", "id": "b", "effect": "forbid", "governs": ["vcs.push"], "scope": "repo"},
        {"file": "AGENTS.md", "line": 1, "text": "Never deploy.", "id": "c", "effect": "forbid", "governs": ["vcs.push"], "scope": "global"},
    ]}
    rule_set, _, problems = reader.read([a, b], VOCABULARY, fake(reply), tmp_path, name="demo")
    notes = reader.widened(rule_set)
    assert [n.split(": ", 1)[1].split()[0] for n in notes] == ["b", "c"] and not problems



def test_a_rule_on_how_to_work_is_kept_as_a_guide_and_never_blocks(tmp_path):
    from rulegate import classify, gate, health

    a = write(tmp_path, "AGENTS.md", "- Write commit messages in English.\n- Every check must pass before work counts as done.\n- Never push.\n")
    reply = {"rules": [
        {"file": "AGENTS.md", "line": 1, "text": "Write commit messages in English.", "id": "english", "effect": "guide", "governs": ["vcs.push"], "scope": "repo"},
        {"file": "AGENTS.md", "line": 2, "text": "Every check must pass before work counts as done.", "id": "checks", "effect": "guide", "governs": [], "scope": "repo"},
        {"file": "AGENTS.md", "line": 3, "text": "Never push.", "id": "no-push", "effect": "forbid", "governs": ["vcs.push"], "scope": "repo"},
    ]}
    rule_set, _, problems = reader.read([a], VOCABULARY, fake(reply), tmp_path, name="demo")
    assert not problems and {r["id"]: r["effect"] for r in rule_set["rules"]} == {"english": "guide", "checks": "guide", "no-push": "forbid"}
    db = store.connect(":memory:")
    store.load(db, {**rule_set, "rules": [r for r in rule_set["rules"] if r["id"] != "no-push"]})
    push = classify.classify(db, {"tool_name": "Bash", "tool_input": {"command": "git push"}, "cwd": str(tmp_path)}, str(tmp_path))[0]
    verdict = gate.check(db, push)
    assert verdict.decision == "allow" and [r["id"] for r in verdict.guides] == ["english"]
    assert "keep in mind: Write commit messages in English." in verdict.explain()
    assert not [p for p in health.run(db) if "english" in str(p) or "checks" in str(p)]


def test_the_reader_is_shown_the_repository_folders(tmp_path):
    for folder in ["notebooks/shared", "pipelines/hl7/tests", ".git/hooks", "node_modules/x", "src/__pycache__", "home/.config"]:
        (tmp_path / folder).mkdir(parents=True)
    assert reader.folder_list(tmp_path, home=tmp_path / "home") == [
        "notebooks", "notebooks/shared", "pipelines", "pipelines/hl7", "pipelines/hl7/tests", "src"]
    assert reader.folder_list(tmp_path, files=["a/b/c.py", ".env", "~/x/y", "n/.cache/z"]) == ["a", "a/b", "n"]
    seen = []
    a = tmp_path / "AGENTS.md"
    a.write_text("- Never delete shared notebooks.\n")
    reader.read([a], VOCABULARY, lambda system, prompt: seen.append(prompt) or '{"rules": []}', tmp_path, tmp_path / "home")
    assert "# Repository folders\nnotebooks\nnotebooks/shared\n" in seen[0]


@pytest.mark.parametrize("name", SETS)
def test_each_sample_holds_the_folders_its_scenarios_use(name):
    """The reader sees a sample's folders on disk, as it would in a real repository."""
    files = EXAMPLES / name / "files"
    scenarios = json.loads((EXAMPLES / name / "scenarios.json").read_text())
    used = reader.folder_list(files, files=scenarios["files"] + [f + "/x" for f in scenarios.get("folders", [])])
    assert set(used) <= set(reader.folder_list(files, files / "home"))


def test_a_never_line_read_as_guidance_is_reported(tmp_path):
    a = write(tmp_path, "AGENTS.md", "- Never delete the exports.\n- Write commit messages in English.\n")
    reply = {"rules": [
        {"file": "AGENTS.md", "line": 1, "text": "Never delete the exports.", "id": "exports", "effect": "guide", "governs": ["delete"], "scope": "repo"},
        {"file": "AGENTS.md", "line": 2, "text": "Write commit messages in English.", "id": "english", "effect": "guide", "governs": [], "scope": "repo"},
    ]}
    _, _, problems = reader.read([a], VOCABULARY, fake(reply), tmp_path, name="demo")
    assert len(problems) == 1 and problems[0].startswith("AGENTS.md:1:") and "blocks nothing" in problems[0]


def test_this_repositorys_never_lines_about_what_is_written_stay_guidance_and_are_flagged():
    # The Mac run of 2026-12-06 read AGENTS.md's key, hook and sample-data lines as guidance and
    # listed them as "says never ... check it". That is the intended reading: each is about what a
    # file holds or what the code does, which no single tool call shows before it runs (no kind in
    # docs/self/vocabulary.json is about a key in a file's content), so a forbid would block nothing
    # right and could only block every write. The flag stays, so a person confirms each such line.
    root = Path(__file__).resolve().parent.parent
    graph = json.loads((root / "docs" / "self" / "graph.json").read_text())
    rules = {r["id"]: r for r in graph["rules"]}
    for rule_id in ("keys-from-environment-only", "hook-never-approves", "sample-data-invented"):
        assert rules[rule_id]["effect"] == "guide"
        assert reader.FORBIDDING.search(rules[rule_id]["text"])
    kinds = {k["id"] for k in json.loads((root / "docs" / "self" / "vocabulary.json").read_text())["kinds"]}
    assert not any("secret" in k or "key" in k for k in kinds)


def test_this_repositorys_hand_written_rules_match_agents_md_line_for_line():
    # The dry run's stand-in model answers from this graph by matching the rule text; when AGENTS.md
    # changed and the graph did not, every rule came back as guidance and the session record had no
    # DO FIRST (dry run of 2026-12-07).
    root = Path(__file__).resolve().parent.parent
    lines = (root / "AGENTS.md").read_text().splitlines()
    for rule in json.loads((root / "docs" / "self" / "graph.json").read_text())["rules"]:
        assert rule["text"] in lines[rule["line"] - 1], rule["id"]


def test_a_repository_in_the_home_folder_keeps_its_own_file_names(tmp_path):
    root = tmp_path / "code" / "shop"
    files = [write(root, "AGENTS.md", "- Never push.\n"), write(root, "src/AGENTS.md", "- Never delete here.\n")]
    note = write(tmp_path, ".agent/notes.md", "- Never read keys.\n")
    names = [reader.display_name(p, root, tmp_path) for p in [*files, note]]
    assert names == ["AGENTS.md", "src/AGENTS.md", "~/.agent/notes.md"]
    assert [reader.default_scope(n) for n in names] == ["repo", "src", "global"]
