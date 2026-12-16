"""The hook's reason starts with what decided the answer: a block first, then a step to do first, then an ask (the
order of cli.ORDER), so the agent reads the blocking rule before anything it could fix."""

import io
import json
import uuid

import pytest

from rulegate import cli
from gate_setups import ORCHARD_FILES, graph, make


@pytest.fixture
def hooked(tmp_path, monkeypatch):
    db = graph("orchard")
    repo = make(tmp_path, ORCHARD_FILES)
    (repo / ".rulegate").mkdir()
    monkeypatch.setattr(cli.store, "connect", lambda path: db)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)

    def answer(command):
        call = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": command},
                "cwd": str(repo), "session_id": uuid.uuid4().hex, "tool_use_id": uuid.uuid4().hex}
        monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(call)))
        return cli.hook_answer({"event": None})

    return answer


@pytest.mark.parametrize("command", [
    "rm src/app.py; rm -rf data/orders", "rm src/app.py && git push --force", "git rebase main; cat .env",
])
def test_a_block_is_the_first_reason(hooked, command):
    worst, reason = hooked(command)
    assert worst == "block"
    assert reason.splitlines()[0].startswith("BLOCK:")


def test_a_step_to_do_first_comes_before_an_ask(hooked):
    worst, reason = hooked("git rebase main; rm src/app.py")
    assert worst == "do_first"
    heads = [line for line in reason.splitlines() if not line.startswith(" ")]
    assert heads[0].startswith("DO FIRST:") and any(h.startswith("ASK THE OWNER:") for h in heads[1:])
