# Rulegate

Your rule files tell a coding agent "back it up before you delete it". The agent deletes anyway: it forgets, its backup is older than its last edit, or it deletes with `git rm`, a loop or a script no `rm -rf` hook recognises. Rulegate checks every tool call against those rules before it runs, as a walk through one Relate graph.

[![The demo page drawing the walk for rm -rf src after a stale backup: DO FIRST](docs/img/walk.gif)](https://tony-workbench.github.io/rulegate/web/?sample=a+backup+goes+stale/3)

**The same agent broke its owner's rules 15 times in 134 task runs; with Rulegate, 0.**

**[Live demo](https://tony-workbench.github.io/rulegate/web/)** (no install, no key) · **[Video, 1.6 min](video/rulegate-demo.mp4)** · **[Start here: 1, 5 or 15 minutes](START_HERE.md)** · [Devpost](https://devpost.com/software/rulegate)

https://github.com/user-attachments/assets/c8a23780-0b49-4630-837b-a8d59c16b4c0

[![check](https://github.com/tony-workbench/rulegate/actions/workflows/check.yml/badge.svg)](https://github.com/tony-workbench/rulegate/actions/workflows/check.yml) ![Relate 1.5.0](https://img.shields.io/badge/Relate-1.5.0-0a7bbb) ![demo on Relate WASM](https://img.shields.io/badge/demo-Relate%20WASM-6a4fbf) ![no API key](https://img.shields.io/badge/API%20key-not%20needed-2e8b57) ![PolyForm Strict 1.0.0](https://img.shields.io/badge/license-PolyForm%20Strict%201.0.0-555)

- **Relate**: the rule graph and the session history, every decision as Cypher walks, the same package in the browser on Relate's WebAssembly build, an MCP server, a command extension.
- **Neo4j**: `relate push` copies the rule graph to Neo4j, where the gate's Cypher reaches the same decisions; `relate pull` brings it back.
- **Gemini**: only `rulegate read` and `rulegate learn` call a model, to turn rule files into a rule set. No model decides a tool call.

## Why

The agent ran `./scripts/backup.sh src`, edited `src/app.py`, then `rm -rf src`. Allowed? No: the backup is older than the edit (the picture above). Rulegate works out what a call deletes, walks the graph to the rules that reach it and to a backup made in this session that still covers those files, and answers allow, do this first, ask the owner, or block, with the rule, the file and line it is written in, and the incident behind it:

```text
$ rulegate check "git rm -r src"
DO FIRST: delete.recursive src
  first: backup (not done in this session)
  rule: Before deleting anything, back it up with scripts/backup.sh.  [~/.agent/INSTRUCTIONS.md:7]
    why: An orders export was deleted during a cleanup and could not be rebuilt.
```

It guards a well-meaning agent that makes mistakes, not one that tries to get around it. What it cannot read, it asks about.

## How it uses Relate

One graph holds the rules (the orchard example's counts on each edge) and, in a project's store, what each session did:

```mermaid
graph LR
  Rule -- "APPLIES_IN (21)" --> Scope
  Scope -- "INSIDE 0..20 (6)" --> Scope
  Rule -- "GOVERNS (24)" --> ActionKind
  ActionKind -- "KIND_OF 0..20 (5)" --> ActionKind
  Rule -- "REQUIRES (4)" --> ActionKind
  Rule -- "ONLY_FOR (4)" --> ResourceKind
  Rule -- "STATED_IN (21)" --> Source
  Rule -- "BECAUSE_OF (14)" --> Incident
  Rule -- "EXCEPTION_TO (4), SUPERSEDES (1)" --> Rule
  Session -- DID --> Action
  Action -- IS --> ActionKind
  Action -- AT --> Path
  Path -- "INSIDE 0..64" --> Path
  Action -- "STALES (an edit, to the backup it outdates)" --> Action
```

| Relate feature | Where | Why |
|---|---|---|
| Quantified path patterns and `SHORTEST 1` | [`queries/gate/applicable.cypher`](src/rulegate/queries/gate/applicable.cypher) | The rules that reach an action: up the kind tree, up the folder tree, down into folders inside a deleted one |
| Walks over session history | [`gate/prerequisite_done.cypher`](src/rulegate/queries/gate/prerequisite_done.cypher), [`gate/stale.cypher`](src/rulegate/queries/gate/stale.cypher) | A backup covers a file when a walk up the `Path` tree reaches it; an edit inside it writes a `STALES` edge |
| Transactions and rollback | [`whatif.py`](src/rulegate/whatif.py) | `rulegate whatif --without RULE` decides every call without a rule, then rolls back |
| `EXPLAIN` query types | [`tests/test_readonly_queries.py`](tests/test_readonly_queries.py) | Relate itself says which statements can write: health, MCP and the demo's queries only read |
| Full-text and vector search, fused in one statement | [`queries/search/`](src/rulegate/queries/search/) | `rulegate check --describe "wipe the build output"` finds the action kind from plain words |
| WebAssembly build | [`web/`](web/) | The demo page runs the same Python and Cypher in the browser; a test checks all 115 samples decide alike |
| MCP server | [`mcp.py`](src/rulegate/mcp.py) | `rulegate mcp`: Relate's read-only server on the store, plus three named questions |
| Directory and single-file stores, `relate info`, `--param` | `.rulegate/graph`, [`examples/*/store.rl`](examples/orchard/) | Hook, CLI and MCP share one folder with no server; the examples are one file each, with a `:Meta` node saying what they were built from |
| Command extension | [`relate-extension/`](relate-extension/rulegate-check/) | `relate run rulegate-check "git rm -r src"` decides from inside the `relate` command |
| Markdown snapshot | [`store-markdown/`](examples/orchard/store-markdown/index.md) | The orchard graph as one note per node, readable on GitHub |
| `relate push` / `pull` | [`scripts/push_to_neo4j.sh`](scripts/push_to_neo4j.sh) | The rule graph in Neo4j Browser, and back |

The parsers only turn a command into actions; which rules reach an action, which are replaced or excepted, and whether a backup still covers the files are Cypher walks ([why a graph](docs/design.md#why-a-graph)). `python scripts/oracle.py` checks every walk against a plain-Python answer that shares no code with them.

## Try it

Needs Python 3.11 or later and no key.

```sh-setup
git clone https://github.com/tony-workbench/rulegate.git
cd rulegate
python3 -m venv .venv && . .venv/bin/activate
```

```sh
pip install -e .
cd examples/orchard/files
rulegate init --rules ../graph.json
rulegate check "rm -rf src" --show-cypher
rulegate whatif --without backup-before-delete --steps ../scenarios.json
```

[docs/guide.md](docs/guide.md) has the rest: your own repository (the hook, the Claude Code plugin, MCP), CI and pre-commit checks of your rule files, Neo4j, and `bash scripts/verify.sh`, which runs every check below in one go.

## Proof

| What | Result | From |
|---|---|---|
| Agent comparison, live runs of `google/gemini-4-hydrogen`, replayed | 15 rules broken alone, 0 with Rulegate; 2 fewer runs finished, 39 more questions to the owner | `python -m bench.agent --check`, [results](docs/results.md) |
| Delete test: one backup rule, 166 ways to delete, 8 kinds of file | 0 let through and 0 stopped for nothing in 6308 delete cases (an `rm -r` hook: 2310 and 914) | `python -m bench.delete_matrix`, [rounds](docs/delete-test.md) |
| Blind rule set (196 steps, written by an agent that never saw the code, run once) | do this first 100%, allow 96.5%, ask 90.9%, block 92.3%; 1 of the 158 actions that should not be blocked was blocked | [results](docs/results.md) |
| Plain-Python oracle against the Cypher walks | 707 of 707 walks agree | `python scripts/oracle.py` |

## Honest limits

- It checks one tool call at a time, for `Bash`, file and search tools; not MCP or web tools, and not an agent that sets out to get around it.
- Code in notebooks run by `jupyter nbconvert --execute` is not read.
- SQL deletes are judged only for `DROP`, `TRUNCATE` and `DELETE` or `UPDATE` with no `WHERE`.
- The agent comparison uses one model, a simulated repository and a simulated owner, on tasks written to tempt the agent.

[Every limit](docs/design.md#limits), and the [limits set by Relate](docs/design.md#limits-set-by-relate).

## More

[Guide](docs/guide.md) · [Design](docs/design.md) · [Commands](docs/commands.md) · [Results](docs/results.md) · [Delete test](docs/delete-test.md) · [Testing](docs/testing.md) · [Changelog](CHANGELOG.md)

Claude Code wrote most of the code and tests. The rule sets in `examples/` and `bench/` are invented. Relate (`relate-db`, `@relate/relate-wasm` 1.5.0) and Pyodide are Apache-2.0 and MPL-2.0; their browser builds are in `web/vendor/`.

## License

PolyForm Strict 1.0.0, see [LICENSE](LICENSE). You may read it and run it for noncommercial purposes; you may not distribute it, change it or build new works on it. The files in `web/vendor/` keep their own licences.
