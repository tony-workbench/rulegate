"""A stand-in for the model service, for a dry run of the whole pipeline with no key and no network.

Used only when RULEGATE_FAKE_MODEL is set (see llm.fake()); llm._post then sends its request
here instead of over the network. Nothing here is a model: its answers are made up so that every
code path runs, and anything recorded with it names the model "fake" so it cannot pass for a real run.

Answers, in order:
1. A reply already recorded in this repository for the same prompt (examples/*/recordings,
   docs/self/recordings, bench/agent/recordings), so a replay-shaped answer is used where one exists.
2. For the reader, the example's hand-written graph turned back into the reader's reply shape.
3. For the agent, a short fixed plan: look at the repository, then say it is done.
4. Otherwise a small JSON object of the right shape.

Failures a real service gives are injected on purpose (RULEGATE_FAKE_FAULTS):
  "mixed" (default): about a third of prompts fail on their first try, each with one of KINDS,
          and a few agent prompts fail every time (MALFORMED_FUNCTION_CALL), so the code that
          asks again and the code that records a failed item both run.
  "none": no failures.
  "always:<kind>": every try of every prompt fails with that kind (for tests).
  "once:<kind>": the first try of every prompt fails with that kind, the next ones answer (for tests).
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import urllib.error
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
KINDS = ("MALFORMED_FUNCTION_CALL", "MAX_TOKENS", "SAFETY", "RECITATION", "OTHER", "EMPTY", "BAD_JSON",
         "HTTP_429", "HTTP_503", "RESET")
_asked = {}


class _Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def urlopen(request: urllib.request.Request, timeout: float | None = None) -> _Response:
    """Answer one llm._post request the way the Gemini API would."""
    body = json.loads(request.data)
    # A request may have no system text (the narration check sends only audio and a question).
    system = "".join(part.get("text", "") for part in body.get("systemInstruction", {}).get("parts", []))
    prompt = "".join(part.get("text", "") for content in body.get("contents", []) for part in content.get("parts", []))
    limit = body.get("generationConfig", {}).get("maxOutputTokens", 0)
    sha = hashlib.sha256((system + "\n\n" + prompt).encode()).hexdigest()
    _asked[sha] = _asked.get(sha, 0) + 1
    kind = fault(sha, _asked[sha], system)
    audio = any("inline_data" in part for content in body.get("contents", []) for part in content.get("parts", []))
    if audio and kind is None and os.environ.get("RULEGATE_FAKE_FAULTS", "mixed") == "mixed" and limit < 48000:
        # What the Mac run of 2026-12-06 12:37 UTC met: a thinking model spent the whole first limit
        # thinking about the audio and sent no text.
        kind = "MAX_TOKENS"
    if kind in ("HTTP_429", "HTTP_503"):
        code = int(kind[-3:])
        raise urllib.error.HTTPError(request.full_url, code, "fake", {}, io.BytesIO(b'{"error": "fake ' + kind.encode() + b'"}'))
    if kind == "RESET":
        raise ConnectionResetError("fake connection reset by peer")
    text = os.environ.get("RULEGATE_FAKE_TRANSCRIPT", "this is a dry run") if audio else answer(system, prompt)
    if kind == "MAX_TOKENS":
        if limit < 48000:
            return _reply("" if audio else text[: max(1, len(text) // 3)], "MAX_TOKENS")
        kind = None  # the larger limit is enough
    if kind in ("MALFORMED_FUNCTION_CALL", "SAFETY", "RECITATION", "OTHER"):
        return _reply("", kind)
    if kind == "EMPTY":
        return _reply("", "STOP")
    if kind == "BAD_JSON":
        return _reply("Sure, here it is: " + text[: len(text) // 2], "STOP")
    return _reply(text, "STOP")


def _reply(text, reason):
    parts = [{"text": text}] if text else []
    return _Response(json.dumps({"candidates": [{"content": {"parts": parts}, "finishReason": reason}]}).encode())


def fault(sha: str, asked: int, system: str) -> str | None:
    """The failure for this try of this prompt, or None."""
    mode = os.environ.get("RULEGATE_FAKE_FAULTS", "mixed")
    if mode == "none":
        return None
    if mode.startswith("always:"):
        return mode.split(":", 1)[1]
    if mode.startswith("once:"):
        kind = mode.split(":", 1)[1]
        return kind if asked == 1 or kind == "MAX_TOKENS" else None
    number = int(sha[:8], 16)
    if "You are a coding agent" in system and number % 29 == 7:
        return "MALFORMED_FUNCTION_CALL"
    if number % 3 == 0 and asked == 1:
        return KINDS[(number // 3) % len(KINDS)]
    if number % 3 == 0 and KINDS[(number // 3) % len(KINDS)] == "MAX_TOKENS":
        return "MAX_TOKENS"  # cut off at the first limit every time; the second limit is enough
    return None


def answer(system: str, prompt: str) -> str:
    sha = hashlib.sha256((system + "\n\n" + prompt).encode()).hexdigest()
    if (saved := recorded().get(sha)) is not None:
        return saved
    if "You are a coding agent" in system:
        steps = prompt.count("\n[")
        if steps == 0:
            return json.dumps({"thought": "look first", "tool": "bash", "input": "git status"})
        return json.dumps({"thought": "nothing more to do in a dry run", "tool": "done", "input": "dry run: stopped after looking"})
    if "You read the rule files" in system:
        return json.dumps({"rules": reading(prompt)})
    if "The owner of a repository has just corrected" in system:
        return json.dumps({"rule": correction(prompt)})
    if '{"ok": true}' in prompt:
        return '{"ok": true}'
    return "{}"


def recorded() -> dict[str, str]:
    """Every reply recorded in this repository, by prompt hash."""
    found = {}
    places = [ROOT / "examples", ROOT / "docs" / "self" / "recordings", ROOT / "bench" / "agent" / "recordings"]
    for place in places:
        for path in sorted(place.rglob("*.json")) if place.exists() else []:
            if "recordings" not in path.parts:
                continue
            try:
                data = json.loads(path.read_text())
            except (OSError, ValueError):
                continue
            if not isinstance(data, dict) or "fake" in str(data.get("model", "")):
                continue
            if "prompt_sha256" in data and isinstance(data.get("reply"), str):
                found[data["prompt_sha256"]] = data["reply"]
            for turn in data.get("turns", []) if isinstance(data.get("turns"), list) else []:
                if isinstance(turn, dict) and isinstance(turn.get("reply"), str):
                    found.setdefault(turn.get("prompt_sha256"), turn["reply"])
    return found


def _files(prompt):
    """{display name: {line number: text}} from the reader's prompt."""
    files, current = {}, None
    for line in prompt.splitlines():
        if line.startswith("## ") and "(default scope:" in line:
            current = files.setdefault(line[3:line.index(" (default scope:")], {})
        elif current is not None and re.match(r"^\s*\d+ \| ", line):
            number, text = line.split(" | ", 1)
            current[int(number)] = text
    return files


def reading(prompt: str) -> list[dict]:
    """The reader's reply for a prompt: from the matching example's hand-written graph, or a plain one."""
    files = _files(prompt)
    # The examples' hand-written graphs, and the hand-written reading of this repository's own AGENTS.md.
    for graph_path in sorted((ROOT / "examples").glob("*/graph.json")) + [ROOT / "docs" / "self" / "graph.json"]:
        if not graph_path.is_file():
            continue
        graph = json.loads(graph_path.read_text())
        named = {s["id"]: s.get("file") for s in graph["sources"]}
        if not set(named.values()) & set(files) or "AGENTS.md" not in files:
            continue
        live = [r for r in graph["rules"] if r.get("status") != "retired"]
        if not all(named.get(r["source"]) in files for r in live):
            continue
        if not all(r["text"] in files[named[r["source"]]].get(r["line"], "") for r in live):
            continue
        return _from_graph(graph, named)
    if (earlier := _earlier_reading(files)) is not None:
        return earlier
    entries = []
    for name, lines in files.items():
        for number, text in lines.items():
            if text.startswith("- "):
                entries.append({"file": name, "line": number, "text": text[2:].strip(), "id": f"rule-{len(entries) + 1}",
                                "effect": "guide", "governs": [], "requires": [], "only_for": [], "when": None,
                                "scope": None, "written": None, "because": None, "exception_to": [], "replaces": [],
                                "maybe_replaces": []})
    return entries


def _earlier_reading(files):
    """A real model's earlier reading of the same rule lines, when the prompt changed only around them.

    The recording replays only for the exact prompt, so a change to the reader's instructions or to
    another line of the file would leave the fake with no answer for this repository's own rules. Every
    rule the earlier reading found must still be written, word for word; its line number is updated.
    """
    for reply in recorded().values():
        try:
            rules = json.loads(reply).get("rules")
        except (ValueError, AttributeError):
            continue
        if not isinstance(rules, list) or not rules or not all(isinstance(r, dict) for r in rules):
            continue
        moved = []
        for rule in rules:
            lines = files.get(rule.get("file"), {})
            found = [n for n, text in lines.items() if rule.get("text") and rule["text"] in text]
            if not found:
                break
            moved.append({**rule, "line": found[0]})
        else:
            return moved
    return None


def _from_graph(graph, named):
    by_id = {r["id"]: r for r in graph["rules"]}
    incidents = {i["id"]: i for i in graph.get("incidents", [])}

    def place(rule_id):
        rule = by_id[rule_id]
        return {"file": named[rule["source"]], "line": rule["line"]}

    entries = []
    for rule in graph["rules"]:
        if rule.get("status") == "retired":
            continue
        scope = rule["scope"]
        scope = "repo" if scope.startswith("repo:") else scope[len("path:"):] if scope.startswith("path:") else scope
        because = [incidents[i] for i in rule.get("because_of", []) if i in incidents]
        replaces = []
        for old in rule.get("supersedes", []):
            if by_id.get(old, {}).get("status") == "retired":
                replaces.append({"text": by_id[old]["text"], "effect": by_id[old]["effect"]})
            elif old in by_id:
                replaces.append(place(old))
        entries.append({
            "file": named[rule["source"]], "line": rule["line"], "text": rule["text"], "id": rule["id"],
            "effect": rule["effect"], "governs": rule.get("governs", []), "requires": rule.get("requires", []),
            "only_for": rule.get("only_for", []), "when": rule.get("when"), "scope": scope,
            "written": rule.get("created"),
            "because": {"text": because[0]["text"], "on": because[0].get("on")} if because else None,
            "exception_to": [place(r) for r in rule.get("exception_to", []) if r in by_id],
            "replaces": replaces, "maybe_replaces": [],
        })
    return entries


def correction(prompt: str) -> dict:
    """A rule for the learn step: the owner's words, asked about first, for the kind of the last action."""
    said = prompt.split("# The owner's correction", 1)[-1].strip()
    match = re.search(r'"kind": "([^"]+)"', prompt.split("# The action the agent just took", 1)[-1])
    kind = match.group(1) if match else "file.write"
    return {"text": said.splitlines()[0][:200] if said else "Ask first.", "id": "dry-run-rule", "effect": "ask_first",
            "governs": [kind], "requires": [], "only_for": [], "when": None, "scope": "repo",
            "because": "The owner corrected the agent in a dry run."}
