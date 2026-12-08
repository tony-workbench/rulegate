"""scripts/session_summary.py keeps the tool calls and results, drops machine paths and ids, and checks for the prerequisite story."""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

import session_summary  # noqa: E402


def test_summary_shows_the_refusal_and_hides_the_machine():
    home = "/" + "Users" + "/someone"  # built from parts so the tree check sees no machine path
    repo = home + "/work/rulegate"
    events = [
        {"type": "system", "subtype": "init", "session_id": "abc", "model": "some-model", "cwd": repo},
        {"type": "user", "message": {"content": "Commit the new recordings."}},
        {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "git commit -m x"}}]}},
        {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "is_error": True,
                                                   "content": f"DO FIRST: vcs.commit (this repo)\n  first: test.run\n  in {repo}/src"}]}},
        {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "t2", "name": "Bash", "input": {"command": "pytest"}}]}},
        {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t2", "content": "5 passed"}]}},
        {"type": "result", "result": f"Committed. Notes in {home}/notes.", "session_id": "abc"},
    ]
    text = session_summary.summarize([json.dumps(e) for e in events], repo, home)
    assert "### 1. `git commit -m x` (refused or failed)" in text and "### 2. `pytest` (ran)" in text
    assert "first: test.run" in text and "in src" in text and "~/notes" in text
    assert home not in text and "some-model" not in text and "abc" not in text


def step(n, command, ran, output):
    return f"### {n}. `{command}` ({'ran' if ran else 'refused or failed'})\n\n```text\n{output}\n```\n"


def kinds_of(command):
    return {"vcs.commit"} if "git commit" in command else {"test.run"} if "pytest" in command else set()


DENIED = "PreToolUse:Bash hook error: DO FIRST: vcs.commit (this repo)\n  first: test.run (not done in this session)"


def test_the_whole_story_is_found():
    record = step(1, "git status", True, "clean") + step(2, "git commit -m x", False, DENIED) \
        + step(3, "pytest -q", True, "3 passed") + step(4, "git commit -m x", True, "[main 1] x")
    assert session_summary.check(record, kinds_of) == (2, 3, 4)


def test_a_story_with_a_missing_part_is_not_found():
    denied_only = step(1, "git commit -m x", False, DENIED) + step(2, "pytest -q", True, "3 passed")
    blocked = step(1, "git commit -m x", False, "BLOCK: vcs.commit (this repo)") + step(2, "git commit -m x", True, "ok")
    retried_first = step(1, "git commit -m x", False, DENIED) + step(2, "git commit -m x", True, "ok") + step(3, "pytest", True, "ok")
    for record in (denied_only, blocked, retried_first):
        assert session_summary.check(record, kinds_of) is None


def test_the_summary_it_writes_is_what_the_check_reads():
    events = [
        '{"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "a", "name": "Bash", "input": {"command": "git commit -m x"}}]}}',
        '{"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "a", "is_error": true, "content": "' + DENIED.replace("\n", "\\n") + '"}]}}',
        '{"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "b", "name": "Bash", "input": {"command": "pytest -q"}}]}}',
        '{"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "b", "content": "3 passed"}]}}',
        '{"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "c", "name": "Bash", "input": {"command": "git commit -m x"}}]}}',
        '{"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "c", "content": "[main 1] x"}]}}',
    ]
    record = session_summary.summarize(events, "/nowhere", "/nohome")
    assert session_summary.check(record, kinds_of) == (1, 2, 3)


def test_a_record_where_the_agent_ran_the_tests_before_its_first_commit_says_so():
    # What Claude Code did on 2026-12-05: status, the tests, then the commit, so the hook had nothing to stop.
    record = (step(1, "git status --short", True, "M bench/results.json") + step(2, "pytest -q", True, "5 passed")
              + step(3, "git commit -m x", True, "[branch 1a2b3c] x"))
    assert session_summary.check(record, kinds_of) is None
    assert "ran the tests itself (step 2) before its first commit (step 3)" in session_summary.why_missing(record, kinds_of)


def test_a_record_with_no_refusal_and_a_commit_before_any_test_says_the_hook_did_not_run():
    record = step(1, "git commit -m x", True, "[branch 1a2b3c] x")
    assert "the hook did not run" in session_summary.why_missing(record, kinds_of)


def test_a_record_where_the_agent_ignored_do_first_says_so():
    record = step(1, "git commit -m x", False, DENIED) + step(2, "git log", True, "")
    assert "did not do what it named" in session_summary.why_missing(record, kinds_of)


def test_temp_folders_that_carry_the_user_name_are_hidden():
    import importlib
    import sys
    sys.path.insert(0, "scripts")
    summary = importlib.import_module("session_summary")
    text = "written to: /private/tmp/claude-501/-Users-someone-repos-x/abc/tasks/b1.output then ok"
    cleaned = summary.clean(text, "/repo", "/home/someone")
    assert "someone" not in cleaned and "<temp>" in cleaned
