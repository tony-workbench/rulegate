"""rulegate mcp serves Relate's own tools and the three named questions over the same store."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from rulegate import cli

EXAMPLE = Path(__file__).parent.parent / "examples" / "orchard" / "graph.json"
pytestmark = pytest.mark.skipif(not shutil.which("relate"), reason="needs the relate command")


def ask(root, *calls):
    messages = [{"jsonrpc": "2.0", "id": 0, "method": "initialize",
                 "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "0"}}},
                {"jsonrpc": "2.0", "method": "notifications/initialized"}]
    messages += [{"jsonrpc": "2.0", "id": n, **call} for n, call in enumerate(calls, 1)]
    result = subprocess.run([sys.executable, "-m", "rulegate.cli", "mcp"], cwd=root, capture_output=True, text=True,
                            input="".join(json.dumps(m) + "\n" for m in messages), timeout=120)
    replies = {m["id"]: m for m in map(json.loads, result.stdout.splitlines())}
    return [replies[n] for n in range(1, len(calls) + 1)]


def tool(name, **arguments):
    return {"method": "tools/call", "params": {"name": name, "arguments": arguments}}


def body(reply):
    assert not reply["result"].get("isError"), reply
    return json.loads(reply["result"]["content"][0]["text"])


@pytest.fixture
def root(tmp_path):
    cli.main(["init", "--rules", str(EXAMPLE), "--dir", str(tmp_path)])
    return tmp_path


def test_tools_and_named_questions(root):
    listed, rules, why, problems, cypher = ask(
        root,
        {"method": "tools/list"},
        tool("rules_for_path", path="data/orders/oct.csv"),
        tool("why_rule", id="backup-before-delete"),
        tool("rule_set_problems"),
        tool("read_cypher", statement="MATCH (r:Rule)-[:BECAUSE_OF]->(:Incident) RETURN count(DISTINCT r) AS n"),
    )
    names = {t["name"] for t in listed["result"]["tools"]}
    assert {"read_cypher", "rules_for_path", "why_rule", "rule_set_problems"} <= names
    covering = {r["rule"] for r in body(rules)["rules"]}
    assert {"never-delete-customer-data", "backup-before-delete"} <= covering
    assert body(why)["because_of"]
    found = {p["check"]: [r["rule"] for r in p["rules"]] for p in body(problems)["problems"]}
    assert found["conflict"] == ["ask-before-dependencies"]
    assert json.loads(cypher["result"]["content"][0]["text"])["rows"][0]["n"] > 0


def test_reads_what_the_hook_wrote(root):
    """The hook records a refused call; the MCP server, opened afterwards, sees each action with its verdict."""
    call = {"tool_name": "Bash", "tool_input": {"command": "rm -rf node_modules && rm src/app.py"}, "cwd": str(root)}
    db = cli.open_graph(root)
    cli.simulate(db, call, root, "s1")
    del db
    [reply] = ask(root, tool("read_cypher", statement="MATCH (:Session {id: 's1'})-[:DID]->(a:Action) RETURN a.verdict AS v ORDER BY a.seq"))
    rows = json.loads(reply["result"]["content"][0]["text"])["rows"]
    assert [r["v"] for r in rows] == ["held", "do_first"]


def raw(root, *lines):
    """Send raw lines after the handshake; return every reply the proxy wrote, in order."""
    start = [{"jsonrpc": "2.0", "id": 0, "method": "initialize",
              "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "0"}}},
             {"jsonrpc": "2.0", "method": "notifications/initialized"}]
    text = "".join(json.dumps(m) + "\n" for m in start) + "".join(line + "\n" for line in lines)
    result = subprocess.run([sys.executable, "-m", "rulegate.cli", "mcp"], cwd=root, capture_output=True, text=True,
                            input=text, timeout=120)
    assert "Traceback" not in result.stderr, result.stderr
    return [m for m in map(json.loads, result.stdout.splitlines()) if m.get("id") != 0]  # all but the reply to initialize


def test_bad_messages_get_an_error_and_the_proxy_keeps_serving(root):
    last = json.dumps({"jsonrpc": "2.0", "id": 9, **tool("why_rule", id="backup-before-delete")})
    replies = raw(root,
                  "{not json",
                  json.dumps([{"jsonrpc": "2.0", "id": 5, "method": "tools/list"}]),
                  json.dumps({"jsonrpc": "2.0", **tool("why_rule", id="backup-before-delete")}),  # no id: a notification
                  json.dumps({"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": ["not", "an", "object"]}),
                  last)
    errors = [r["error"]["code"] for r in replies if "error" in r and r.get("id") is None]
    assert -32700 in errors and -32600 in errors
    assert body(next(r for r in replies if r.get("id") == 9))["because_of"]
    assert all(r.get("id") != 5 for r in replies)  # the array was refused as a whole, not run


def test_a_read_that_times_out_leaves_nothing_behind(monkeypatch):
    from rulegate import mcp

    proxy = mcp.Proxy.__new__(mcp.Proxy)
    proxy.private, proxy.ids, proxy.child_lock = {}, iter(range(1, 100)), __import__("threading").Lock()
    monkeypatch.setattr(proxy, "_send_child", lambda message: None, raising=False)
    monkeypatch.setattr(mcp, "READ_TIMEOUT", 0.05)
    with pytest.raises(RuntimeError, match="did not answer"):
        proxy.read("RETURN 1")
    assert proxy.private == {}


def test_finished_workers_are_not_kept():
    import threading

    from rulegate import mcp

    proxy = mcp.Proxy.__new__(mcp.Proxy)
    proxy.workers = []
    for _ in range(5):
        proxy._start(lambda: None)
    for worker in list(proxy.workers):
        worker.join()
    proxy._start(threading.Event().wait, 0.01)
    assert len(proxy.workers) == 1
