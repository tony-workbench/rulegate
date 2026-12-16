"""The browser demo's Python side. The page runs this package under Pyodide and
hands it a Relate store compiled to WebAssembly, so the decisions on the page
come from the same code and the same Cypher as `rulegate check`."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Protocol

from . import cli, gate, health, queries, store, whatif

CHAIN = queries.get("web/chain")
RULES = queries.get("web/rules")
# The demo draws what a "do this first" rule needs with the gate's own query (STALES edges included).
PREREQUISITE = gate.PREREQUISITE_DONE
RULE_TEXT = queries.get("rule_text")


class Rows(list):
    """Query rows, with the `.single()` the Python driver offers."""

    def single(self) -> dict | None:
        return self[0] if self else None


class JsStore(Protocol):
    """The relate-wasm store as Pyodide hands it over: JSON text in, JSON text out."""

    def execute(self, statement: str, params: str | None) -> str: ...


class WasmDB:
    """The relate-wasm store with the `execute(statement, params)` shape the package uses."""

    def __init__(self, js_db: JsStore) -> None:
        self.js = js_db
        self.log = None  # a list while a decision is being made: every statement Relate ran

    def execute(self, statement: str, params: dict | None = None) -> Rows:
        began = time.perf_counter()
        envelope = json.loads(self.js.execute(statement, json.dumps(params) if params else None))
        if envelope.get("error"):
            raise RuntimeError(f"{envelope['error']}\n{statement}")
        if self.log is not None:
            self.log.append({"statement": statement, "params": params or {}, "rows": envelope["rows"],
                             "ms": round((time.perf_counter() - began) * 1000, 2)})
        return Rows(envelope["rows"])


def call_for(step: dict, root: str) -> dict:
    """The hook input for one scenario step, the same way tests/test_scenarios.py builds it."""
    cwd = os.path.join(root, step.get("cwd", "")).rstrip("/") or root
    if step["tool"] == "Bash":
        return {"tool_name": "Bash", "tool_input": {"command": step["command"]}, "cwd": cwd}
    path = step["path"] if step["path"].startswith(("/", "~")) else os.path.join(root, step["path"])
    return {"tool_name": step["tool"], "tool_input": {"file_path": path}, "cwd": cwd}


class Demo:
    """One example rule set loaded into a fresh in-page store."""

    def __init__(self, js_db: JsStore, folder: Path | str, root: str = "/repo") -> None:
        self.folder = folder
        self.db = WasmDB(js_db)
        for statement in store.SCHEMA:
            self.db.execute(statement)
        folder = Path(folder)
        store.load(self.db, json.loads((folder / "graph.json").read_text()))
        self.scenarios = json.loads((folder / "scenarios.json").read_text())
        self.root = root
        for name in self.scenarios["files"] + self.scenarios.get("tools", []):
            path = Path(root) / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("")
        for name in self.scenarios.get("folders", []):
            (Path(root) / name).mkdir(parents=True, exist_ok=True)

    def rule_count(self) -> int:
        return self.db.execute(queries.get("rule_count")).single()["n"]

    def samples(self) -> str:
        """Every scenario step, in session order, as JSON for the sample list."""
        out = []
        for session in self.scenarios["sessions"]:
            for number, step in enumerate(session["steps"]):
                out.append({"session": session["name"], "step": number, "tool": step["tool"],
                            "text": step.get("command") or f"{step['tool']} {step['path']}",
                            "cwd": step.get("cwd", ""), "expect": step["expect"]})
        return json.dumps(out)

    def run_step(self, session: str, number: int) -> str:
        step = next(s for s in self.scenarios["sessions"] if s["name"] == session)["steps"][number]
        return self._run(call_for(step, self.root), session)

    def run_command(self, command: str, session: str = "typed", cwd: str = "") -> str:
        return self._run(call_for({"tool": "Bash", "command": command, "cwd": cwd}, self.root), session)

    def _run(self, call, session):
        self.db.log = []
        try:
            # No tool runs on the page: an allowed sample is taken to run and work, as PostToolUse would report.
            worst, verdicts = cli.simulate(self.db, call, self.root, session)
            # Every statement Relate ran for this call, deciding and recording it, before the drawing's own queries.
            ran = {"statements": len(self.db.log), "ms": round(sum(q["ms"] for q in self.db.log), 1)}
            return self._result(worst, verdicts, session, ran)
        finally:
            self.db.log = None

    def whatif(self, rule_id: str, js_db: JsStore) -> str:
        """Every sample, decided with the rule and without it, on a throwaway copy of the graph in `js_db`
        (the browser build of Relate has no transactions to roll back). The page's own graph is not touched."""
        copy = Demo(js_db, self.folder, self.root + "-whatif")
        try:
            result = whatif.run(copy.db, copy.scenarios, [rule_id], copy.root, throwaway=True)
        except whatif.WhatIfError as error:
            return json.dumps({"error": str(error)})
        return json.dumps(result)

    def _result(self, worst, verdicts, session, ran=None):
        actions = []
        for verdict in verdicts:
            item = verdict.to_dict()
            item["text"] = (verdict.action.text or "").replace(self.root + "/", "")
            item["explain"] = verdict.explain()
            item["rule_text"] = [{"id": r["id"], "text": r["text"], "why": r["why"], "source": r["source"]}
                                 for r in verdict.decisive]
            item["set_aside_text"] = [{"id": r["id"], "text": r["text"], "reason": why} for r, why in verdict.set_aside]
            # The walks Relate ran for this action, as run: the one that found the rules that
            # reach it, and the ones that read the state of what a "do this first" rule needs.
            walks = [q for q in self.db.log if q["statement"] == gate.APPLICABLE
                     and q["params"].get("kind") == verdict.action.kind and q["params"].get("target") == verdict.action.target]
            drawn = len(self.db.log)
            item["graph"] = self.graph(verdict, session) if verdict.action.kind else None
            item["cypher"] = [{**q, "name": "APPLICABLE"} for q in walks[-1:]]
            item["cypher"] += [{**q, "name": "PREREQUISITE"} for q in self.db.log[drawn:] if q["statement"] == PREREQUISITE]
            actions.append(item)
        return json.dumps({"decision": worst, "actions": actions, "relate": ran}, default=str)

    def graph(self, verdict: gate.Verdict, session: str = "typed") -> dict:
        """The part of the graph that decided one action: its kind chain, its scope
        chain, the rules that reached it and the edges between them. A "do this
        first" rule also gets the state of what it requires in this session."""
        chain = self.db.execute(CHAIN, {"kind": verdict.action.kind, "scope": verdict.scope or "global"}).single()
        decisive = [r["id"] for r in verdict.decisive]
        aside = [r["id"] for r, _ in verdict.set_aside]
        rules = [dict(r) for r in self.db.execute(RULES, {"rules": decisive + aside})]
        for rule in rules:
            rule["role"] = "decisive" if rule["id"] in decisive else "set_aside"
            rule["prerequisites"] = [self.prerequisite(required, verdict.action.target or "", session)
                                     for required in rule["requires"]] if rule["role"] == "decisive" else []
        return {"kinds": chain["kinds"] if chain else [verdict.action.kind],
                "scopes": chain["scopes"] if chain else [verdict.scope],
                "rules": rules}

    def prerequisite(self, required: str, target: str, session: str) -> dict:
        """What a "do this first" rule needs, and its state: missing, stale (with the
        actions whose STALES edges reach it) or done (with the action that did it)."""
        row = gate.prerequisite(self.db, session, required, target)
        shown = lambda text: (text or "").replace(self.root + "/", "").replace(self.root, ".")  # noqa: E731
        if not row:
            return {"kind": required, "target": target, "state": "missing", "done_by": "", "changed_by": []}
        changed = [shown(t) for t in row["changed_by"] if t]
        return {"kind": required, "target": target, "state": "stale" if changed else "done",
                "done_by": shown(row["done_by"]), "changed_by": changed}

    def health(self) -> str:
        """Each problem: the rule, what is on the other side of the missing edge, and both rules' words."""
        problems = []
        for name, advice, rows in health.run(self.db):
            for row in rows:
                other = row.get("newer") if name == "exception to a replaced rule" else row.get("other")
                if name == "replaced but still written down":
                    other = row.get("at")
                problems.append({"check": name, "advice": advice, "rule": row["rule"], "other": other,
                                 "text": self._rule_text(row["rule"]), "other_text": self._rule_text(other)})
        return json.dumps(problems)

    def _rule_text(self, rule_id):
        """A rule's own words, so a card can show more than its id."""
        if not rule_id:
            return ""
        rows = list(self.db.execute(RULE_TEXT, {"id": rule_id}))
        return rows[0]["text"] if rows else ""
