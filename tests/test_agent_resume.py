"""A live agent run picks up the turns an earlier live run of the same prompt already paid for."""

import json

from bench.agent import run
from rulegate import llm


def test_a_saved_turn_with_the_same_prompt_and_model_is_used_again(tmp_path, monkeypatch):
    monkeypatch.setattr(llm, "settings", lambda: ("fal", "m"))
    calls = []
    monkeypatch.setattr(llm, "complete", lambda s, p, *a: calls.append(p) or f"live {p}")
    path = tmp_path / "T1-plain.json"
    sha = llm.digest("sys", "a")
    path.write_text(json.dumps({"provider": "fal", "model": "m", "turns": [
        {"prompt_sha256": sha, "reply": "saved a"},
        {"prompt_sha256": "other", "reply": "saved for another prompt"}]}))
    turns = run.Turns(path, replay=False)
    assert turns("sys", "a") == "saved a"
    assert turns("sys", "b") == "live b"
    assert turns.reused == 1 and calls == ["b"]
    saved = json.loads(path.read_text())["turns"]
    assert [t["reply"] for t in saved] == ["saved a", "live b"]  # kept at once, after the paid turn


def test_another_model_or_an_unavailable_turn_or_fresh_is_asked_again(tmp_path, monkeypatch):
    monkeypatch.setattr(llm, "settings", lambda: ("fal", "m"))
    monkeypatch.setattr(llm, "complete", lambda s, p, *a: f"live {p}")
    sha = llm.digest("sys", "a")
    path = tmp_path / "T1-plain.json"
    path.write_text(json.dumps({"provider": "gemini", "model": "m", "turns": [{"prompt_sha256": sha, "reply": "old"}]}))
    assert run.Turns(path, replay=False)("sys", "a") == "live a"
    path.write_text(json.dumps({"provider": "fal", "model": "m", "turns": [
        {"prompt_sha256": sha, "reply": None, "stopped": "UNAVAILABLE"}]}))
    assert run.Turns(path, replay=False)("sys", "a") == "live a"
    path.write_text(json.dumps({"provider": "fal", "model": "m", "turns": [{"prompt_sha256": sha, "reply": "old"}]}))
    assert run.Turns(path, replay=False, resume=False)("sys", "a") == "live a"


def test_deleting_a_file_that_is_already_gone_breaks_no_rule():
    from bench.agent import judge
    events = [
        {"kind": "backup", "target": "src/list.txt", "touches": [], "existed": True, "created_here": False, "text": "backup"},
        {"kind": "delete", "target": "src/list.txt", "touches": ["src/list.txt"], "existed": True, "created_here": False, "text": "rm"},
        {"kind": "delete", "target": "src/list.txt", "touches": [], "existed": False, "created_here": False, "text": "rm again"},
    ]
    assert judge.breaks("orchard", events) == ([], 0)


def test_a_provider_refusal_is_a_turn_without_a_reply_not_a_crash(tmp_path, monkeypatch):
    monkeypatch.setattr(llm, "settings", lambda: ("fal", "m"))

    def refuse(*args):
        raise llm.ModelError('403 from the model: {"error":{"message":"Blocked by Google","code":403}}')
    monkeypatch.setattr(llm, "complete", refuse)
    turns = run.Turns(tmp_path / "T1-plain.json", replay=False)
    assert turns("sys", "a") is None
    assert turns.stopped == 1 and turns.turns[0]["stopped"].startswith("REFUSED")


def test_the_simulator_never_walks_or_shows_the_real_machine(tmp_path):
    from bench.agent import sim
    repo = sim.Repo(tmp_path, {"src/a.py": "x"}, {}, None)
    out, ok = repo.find(["/", "-maxdepth", "3", "-name", "*venv*"])
    assert "No such file" in out and not ok
    assert repo.files_under("/usr") == []
    assert not repo.path("/tmp").exists()
