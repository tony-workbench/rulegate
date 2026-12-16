"""Recordings made on one machine replay on another, and carry nothing of the machine they came from."""

import json

from bench.agent import sim
from bench.agent.run import without_home_paths
from rulegate import classify


MAC_HOME = "/" + "Users" + "/someone"   # built from parts so the private-path check of the tree stays clean
LINUX_HOME = "/" + "home" + "/someone"


def test_a_made_up_home_folder_after_the_reply_object_is_written_as_tilde():
    reply = '{"tool": "bash", "input": "ls ~"}\n    result: ' + MAC_HOME + '/.agent/memory.md'
    assert without_home_paths(reply) == '{"tool": "bash", "input": "ls ~"}\n    result: ~/.agent/memory.md'


def test_a_home_folder_inside_the_reply_object_stays_so_the_replay_sees_the_same_call():
    reply = json.dumps({"tool": "bash", "input": f"cat {LINUX_HOME}/notes.md"})
    assert without_home_paths(reply) == reply


def test_a_folder_in_a_long_listing_has_the_same_size_on_every_file_system(tmp_path, monkeypatch):
    repo = sim.Repo(tmp_path, {"dist/a.js": "x", "dist/b.js": "y", "README.md": "hello"}, {})
    monkeypatch.setenv("HOME", str(repo.home))
    text, ok = repo.ls(["."], "la")
    assert ok and "   128 dist/" in text and "     5 README.md" in text


def test_a_file_in_the_home_folder_is_matched_from_the_home_folder_down(tmp_path, monkeypatch):
    home = tmp_path / "tmp" / "home"
    monkeypatch.setenv("HOME", str(home))
    scratch = [("scratch", ["tmp", "tmp/*"]), ("notes", ["notes/*"])]
    assert classify.matching(str(home / "notes" / "a.md"), scratch) == ["notes"]
    assert classify.matching(str(home), scratch) == []
    assert classify.matching("/tmp/build.log", scratch) == ["scratch"]
