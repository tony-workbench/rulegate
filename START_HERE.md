# Start here

Rulegate checks each tool call a coding agent makes against the owner's rule files before it runs, as walks through one Relate graph. Pick a path; each step says what you should see.

## 1 minute: the browser, no install

1. Open [the demo on a stale backup](https://tony-workbench.github.io/rulegate/web/?sample=a+backup+goes+stale/3). The agent backed up `src`, edited `src/app.py`, then ran `rm -rf src`. You see **DO FIRST**, the walk from the command to the rule, and the backup crossed out as **out of date**, joined by `STALES` to the edit.
2. Click **Without backup-before-delete?** under the graph. You see **Without backup-before-delete: 7 of 60 sample calls change**, each from DO FIRST to ALLOW or ASK. The page's own graph is unchanged.
3. Click **Cypher**: the statements Relate ran, with parameters, rows and times.

Other links: [the replay of one agent task](https://tony-workbench.github.io/rulegate/web/) (agent alone beside agent with Rulegate), [the delete test](https://tony-workbench.github.io/rulegate/web/?tab=matrix), [rule health](https://tony-workbench.github.io/rulegate/web/?tab=health), [a typed command](https://tony-workbench.github.io/rulegate/web/?cmd=git+rm+-r+src).

## 5 minutes: the command line, no key

Python 3.11 or later. After `git clone https://github.com/tony-workbench/rulegate.git && cd rulegate && python3 -m venv .venv && . .venv/bin/activate`:

```sh
pip install -e .
cd examples/orchard/files
rulegate init --rules ../graph.json
rulegate check "rm data/orders/oct.csv"
rulegate check "rm -rf node_modules"
rulegate check "rm -rf src" --show-cypher
rulegate whatif --without backup-before-delete --steps ../scenarios.json
```

You should see:

```text
BLOCK: delete data/orders/oct.csv
  rule: Never delete customer or order data. Ask the owner.  [AGENTS.md:7]
    why: An orders export was deleted during a cleanup and could not be rebuilt.

ALLOW: delete.recursive node_modules
  rule: Caches and build output can be deleted without a backup.  [~/.agent/INSTRUCTIONS.md:9]
  ...
  set aside: Before deleting anything, back it up with scripts/backup.sh. (caches-delete-freely is an exception to it)

DO FIRST: delete.recursive src
  first: backup (not done in this session)
  ...
Relate ran 16 statements in ... ms (src/rulegate/queries/<name>.cypher):
  ...
  gate/applicable           ...

Without backup-before-delete, 7 of 60 tool calls are decided differently:
  cleanup #2              rm src/app.py                  DO FIRST -> ALLOW
  ...
Rolled back: the store holds 67 nodes and 109 relationships, as before.
```

## 15 minutes: check the claims

```sh-long
pip install -e ".[test]" && python -m playwright install --only-shell chromium
bash scripts/verify.sh
```

It ends with `ALL CHECKS PASSED (12)`: every test (the demo page in headless Chromium included), the delete test against its committed table, the agent comparison replayed from its recordings, the demo story and `bench/results.rl` rebuilt from them, the oracle, the repository's own rule set, a what-if rollback, the README's numbers against the saved results, and a scan for keys. With the `relate` command installed ([guide](docs/guide.md#setup-and-run)), ask the stores directly:

```sh-relate
relate -d examples/orchard/store.rl --read-only --markdown --param rule=never-delete-customer-data 'MATCH (r:Rule {id: $rule})-[:BECAUSE_OF]->(i:Incident) RETURN r.text AS rule, i.text AS why'
relate -d bench/results.rl --read-only --markdown "MATCH (r:Run)-[:STEP]->(:Step)-[:BROKE]->(o:OwnerRule) RETURN r.arm AS arm, count(*) AS breaks ORDER BY arm"
```

The second prints one row, `plain` with 15 breaks: no step of a run with the hook broke a rule.

## What to check

| Criterion | Check | Expect |
|---|---|---|
| Relate and connected context (30) | `src/rulegate/queries/gate/applicable.cypher`: quantified path patterns and `SHORTEST 1` up the kind and folder trees | `python scripts/oracle.py` → `agree on all 707 walks` |
| | Relate says which statements can write | `pytest tests/test_readonly_queries.py` passes |
| | Same Python and Cypher in the browser on relate-wasm | `pytest tests/test_web.py -k alike` → both examples, 115 samples, same decisions |
| | Transactions: decide without a rule, roll back | `rulegate whatif ...` ends `Rolled back: ... as before.` |
| Functionality and completeness (25) | Delete test | `python -m bench.delete_matrix` → `rulegate` 0 let through, 0 stopped for nothing, 6308 cases |
| | Agent comparison, replayed with no key | `python -m bench.agent --check` passes; 15 breaks alone, 0 with the hook |
| | Claude Code hook, plugin, MCP, CI action, pre-commit | [guide](docs/guide.md#use-it-on-your-own-repository), [CI checks](docs/guide.md#check-rule-files-in-ci) |
| Usefulness (20) | A stale backup does not count | 1-minute path, step 1 |
| | Every decision names the rule, its file and line, and the incident | 5-minute path |
| Documentation (15) | README, this file, [guide](docs/guide.md), [design](docs/design.md), [commands](docs/commands.md) | `bash scripts/fresh_clone_check.sh` runs every command in README, guide and this file from a clean clone |
| Creativity (10) | The rules as a graph that also holds the session's history (backups, edits that make them stale) | [Why a graph](docs/design.md#why-a-graph) |

## Required items

| Item | Where |
|---|---|
| Public repository, PolyForm Strict 1.0.0 licence | this repository, [LICENSE](LICENSE) |
| Setup instructions | [README: Try it](README.md#try-it), [guide](docs/guide.md#setup-and-run) |
| Demo video, under 2 minutes | [video/rulegate-demo.mp4](video/rulegate-demo.mp4), also playing at the top of the README |
| Live demo | https://tony-workbench.github.io/rulegate/web/ |
| How Relate is used | [README: How it uses Relate](README.md#how-it-uses-relate), [design](docs/design.md#relate-features-used) |

## What is real, replayed or invented

| | Status |
|---|---|
| The gate, the hook, the stores, every Cypher statement | Real: runs here, on your machine and in the page |
| Agent comparison | Real live runs of one model, saved; they replay with no key |
| The repositories, owners and rule files in `examples/` and `bench/` | Invented |
| Delete test cases | Generated from one rule, 8 kinds of file and 166 ways to delete |

What it misses: [Limits](docs/design.md#limits) and [Limits set by Relate](docs/design.md#limits-set-by-relate).
