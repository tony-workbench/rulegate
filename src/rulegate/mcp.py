"""`rulegate mcp`: Relate's own MCP server on the rule store, plus three named questions.

Starts `relate serve --mcp stdio --read-only=live` on the project's store and
passes every message through. It adds three tools an agent can call without
writing Cypher; each is answered by sending the matching statement from
queries/ to Relate's `read_cypher`, so every answer comes from the same store
the hook writes to.
"""

import itertools
import json
import os
import queue
import shutil
import subprocess
import sys
import threading
from collections.abc import Iterable
from pathlib import Path

from . import classify, queries

TOOLS = [
    {
        "name": "rules_for_path",
        "title": "Rules that cover a path",
        "description": "Every active rule that covers a file or folder in this repository, nearest scope first, plus the rules in folders inside it. A rule limited to some kinds of file (secrets, customer data) is listed only when the path is, or holds, such a file.",
        "inputSchema": {"type": "object", "properties": {"path": {"type": "string", "description": "A path inside the repository, or an absolute path."}}, "required": ["path"]},
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "why_rule",
        "title": "Why a rule exists",
        "description": "Where a rule is written, what went wrong that led to it, what it replaced, its exceptions, and other rules from the same cause.",
        "inputSchema": {"type": "object", "properties": {"id": {"type": "string", "description": "The rule id, as a decision or rules_for_path shows it."}}, "required": ["id"]},
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "rule_set_problems",
        "title": "Problems in the rule set",
        "description": "Rules that conflict, replaced rules still written down, exceptions to replaced rules, prerequisites nothing can satisfy, and restrictions with no reason recorded.",
        "inputSchema": {"type": "object", "properties": {}},
        "annotations": {"readOnlyHint": True},
    },
]
NAMES = {tool["name"] for tool in TOOLS}
# Seconds to wait for Relate to answer one statement.
READ_TIMEOUT = 60
# Entries of a folder looked at to find the kinds of file it holds.
WALK_LIMIT = 20000


class Proxy:
    def __init__(self, root: Path | str, database: Path | str, relate: str = "relate") -> None:
        self.root = str(root)
        self.child = subprocess.Popen(
            [relate, "serve", "--mcp", "stdio", "--database", str(database), "--read-only=live"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1,
        )
        self.out_lock, self.child_lock = threading.Lock(), threading.Lock()
        self.private, self.lists, self.workers = {}, set(), []
        self.ids = itertools.count(1)
        threading.Thread(target=self._read_child, daemon=True).start()

    def _send_child(self, message):
        with self.child_lock:
            self.child.stdin.write(json.dumps(message) + "\n")
            self.child.stdin.flush()

    def _send_host(self, message):
        with self.out_lock:
            sys.stdout.write(json.dumps(message) + "\n")
            sys.stdout.flush()

    def _read_child(self):
        for line in self.child.stdout:
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if not isinstance(message, dict):
                continue
            key = json.dumps(message.get("id"))
            if key in self.private:
                self.private.pop(key).put(message)
                continue
            if key in self.lists and "result" in message:
                self.lists.discard(key)
                message["result"]["tools"] = message["result"].get("tools", []) + TOOLS
            self._send_host(message)

    def read(self, statement: str, parameters: dict | None = None) -> list[dict]:
        """Run one statement through Relate's read_cypher and return its rows."""
        key = f"rulegate-{next(self.ids)}"
        reply = queue.Queue()
        self.private[json.dumps(key)] = reply
        try:
            self._send_child({"jsonrpc": "2.0", "id": key, "method": "tools/call",
                              "params": {"name": "read_cypher", "arguments": {"statement": statement, "parameters": parameters or {}}}})
            message = reply.get(timeout=READ_TIMEOUT)
        except queue.Empty:
            raise RuntimeError(f"Relate did not answer within {READ_TIMEOUT} seconds") from None
        finally:
            self.private.pop(json.dumps(key), None)
        result = message.get("result") or {}
        if "error" in message or result.get("isError"):
            raise RuntimeError(json.dumps(message.get("error") or result.get("content")))
        return json.loads(result["content"][0]["text"])["rows"]

    def answer(self, name: str, arguments: dict) -> dict:
        if name == "rules_for_path":
            target, full = classify.relative(arguments["path"], self.root, self.root)
            resources = self.resources_of(target, full)
            rules = self.read(queries.get("mcp/rules_for_path"), {"target": target, "resources": resources})
            return {"path": target, "file_kinds": resources, "rules": rules}
        if name == "why_rule":
            rows = self.read(queries.get("health/why"), {"id": arguments["id"]})
            return rows[0] if rows else {"error": f"no rule with id {arguments['id']}"}
        return {"problems": [{"check": check, "advice": advice, "rules": self.read(statement)} for check, advice, statement in queries.checks()]}

    def resources_of(self, target: str, full: str) -> list[str]:
        """The resource kinds of a path, as the gate reads them: the path's own, and for a folder those
        of the files in it (after WALK_LIMIT entries, every kind, so no rule is left out)."""
        resources = [(r["id"], r["globs"] or []) for r in self.read(queries.get("resources"))]
        found = set(classify.matching(target, resources))
        if full and os.path.isdir(full):
            prefix = "" if target == "" else target.rstrip("/") + "/"
            found |= {rid for rid, globs in resources if prefix and any(g.startswith(prefix) for g in globs)}
            count = 0
            for dirpath, dirnames, filenames in os.walk(full):
                dirnames[:] = [d for d in dirnames if d not in (".rulegate", ".git")]
                for entry in filenames + dirnames:
                    count += 1
                    if count > WALK_LIMIT:
                        return sorted(rid for rid, _ in resources)
                    rel, _ = classify.relative(os.path.join(dirpath, entry), self.root, self.root, case=False)
                    found |= set(classify.matching(rel, resources))
        return sorted(found)

    def _call(self, message):
        params = message.get("params") or {}
        try:
            body, failed = self.answer(params["name"], params.get("arguments") or {}), False
        except Exception as error:  # report it to the agent; the proxy keeps serving
            body, failed = {"error": str(error)}, True
        text = json.dumps(body, default=str, indent=1)
        self._send_host({"jsonrpc": "2.0", "id": message["id"],
                         "result": {"content": [{"type": "text", "text": text}], "isError": failed}})

    def _error(self, code, text, id=None):
        self._send_host({"jsonrpc": "2.0", "id": id, "error": {"code": code, "message": text}})

    def _start(self, target, *args):
        """Run one named question in its own thread; finished threads are let go."""
        self.workers = [w for w in self.workers if w.is_alive()]
        worker = threading.Thread(target=target, args=args, daemon=True)
        worker.start()
        self.workers.append(worker)

    def serve(self, lines: Iterable[str]) -> None:
        for line in lines:
            if not line.strip():
                continue
            try:
                message = json.loads(line)
            except ValueError:
                self._error(-32700, "Parse error: the message is not JSON")
                continue
            if not isinstance(message, dict):
                self._error(-32600, "Invalid Request: send one JSON object per message")
                continue
            params = message.get("params")
            if message.get("method") == "tools/call" and isinstance(params, dict) and params.get("name") in NAMES:
                if "id" in message:  # a call with no id is a notification, and gets no answer
                    self._start(self._call, message)
                continue
            if message.get("method") == "tools/list":
                self.lists.add(json.dumps(message.get("id")))
            self._send_child(message)
        self.close()

    def close(self) -> None:
        for worker in self.workers:
            worker.join(timeout=90)
        try:
            self.child.stdin.close()
        except OSError:
            pass
        self.child.wait(timeout=30)


def unavailable(reason: str) -> None:
    """Say why the server cannot start. Started by Claude Code (input not a terminal), serve that reason over MCP
    (mcp_status), so the agent sees one tool that explains it rather than a server that failed to start; typed
    in a terminal, print it and exit."""
    if sys.stdin is None or sys.stdin.isatty():
        sys.exit(reason)
    from . import mcp_status

    print(reason, file=sys.stderr)
    mcp_status.serve(reason)


def main(root: Path | None, database: Path | str) -> None:
    if root is None:
        return unavailable("No .rulegate folder here or above it. Run: rulegate init --rules <file>")
    relate = shutil.which("relate")
    if not relate:
        return unavailable("rulegate mcp needs the relate command. Install it: https://github.com/relatedb/relate#install")
    if not Path(database).exists():
        return unavailable(f"No rule store at {database}. Run rulegate init first.")
    Proxy(root, database, relate).serve(sys.stdin)
