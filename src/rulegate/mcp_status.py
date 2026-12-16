"""A small MCP server that only says why Rulegate's MCP server cannot start, and how to fix it.

`rulegate mcp` needs the `relate` command and a rule store, and the plugin's MCP entry needs the
`rulegate` command. When one is missing, this server starts in their place, so Claude Code shows a
connected server with one tool, `rulegate_status`, instead of a start failure. It answers the
handshake, `ping`, `tools/list` and `tools/call`; anything else gets "method not found".

Standard library only: the plugin loads this file by its path when Rulegate is not installed.
"""

import json
import sys
from collections.abc import Iterable
from typing import TextIO

VERSION = "0.1.0"
TOOL = {
    "name": "rulegate_status",
    "title": "Why Rulegate's rule tools are missing",
    "description": "Says why Rulegate's MCP server is not running here and what to do. The rule tools "
                   "(rules_for_path, why_rule, rule_set_problems) come back once that is fixed.",
    "inputSchema": {"type": "object", "properties": {}},
    "annotations": {"readOnlyHint": True},
}


def reply(message: dict, reason: str) -> dict | None:
    """The answer to one message, or None for a notification or a message that needs none."""
    method, key = message.get("method"), message.get("id")
    if "id" not in message:
        return None
    if method == "initialize":
        params = message.get("params") if isinstance(message.get("params"), dict) else {}
        result = {"protocolVersion": params.get("protocolVersion") or "2025-06-18",
                  "capabilities": {"tools": {}},
                  "serverInfo": {"name": "rulegate", "version": VERSION},
                  "instructions": f"Rulegate's rule tools are not available: {reason}"}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": [TOOL]}
    elif method == "tools/call":
        params = message.get("params") if isinstance(message.get("params"), dict) else {}
        if params.get("name") != TOOL["name"]:
            return {"jsonrpc": "2.0", "id": key,
                    "error": {"code": -32602, "message": f"Unknown tool {params.get('name')!r}: {reason}"}}
        result = {"content": [{"type": "text", "text": reason}], "isError": False}
    else:
        return {"jsonrpc": "2.0", "id": key, "error": {"code": -32601, "message": f"Method not found: {method}"}}
    return {"jsonrpc": "2.0", "id": key, "result": result}


def serve(reason: str, lines: Iterable[str] | None = None, out: TextIO | None = None) -> None:
    """Answer MCP messages, one JSON object per line, until the input ends."""
    lines = sys.stdin if lines is None else lines
    out = sys.stdout if out is None else out
    for line in lines:
        if not line.strip():
            continue
        try:
            message = json.loads(line)
        except ValueError:
            answer = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error: the message is not JSON"}}
        else:
            if isinstance(message, dict):
                answer = reply(message, reason)
            else:
                answer = {"jsonrpc": "2.0", "id": None,
                          "error": {"code": -32600, "message": "Invalid Request: send one JSON object per message"}}
        if answer is not None:
            out.write(json.dumps(answer) + "\n")
            out.flush()


if __name__ == "__main__":
    serve(" ".join(sys.argv[1:]) or "Rulegate's MCP server could not start.")
