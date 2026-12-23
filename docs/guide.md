# Guide

How to run Rulegate on the examples and on your own repository, and where everything is. Each section starts in the `rulegate` folder.

## Setup and run

Needs Python 3.11 or later and no API key.

1. Get the code and install it in a virtual environment:
   ```sh-setup
   git clone https://github.com/tony-workbench/rulegate.git
   cd rulegate
   python3 -m venv .venv && . .venv/bin/activate
   ```
   ```sh
   pip install -e .
   ```
2. Load the rules of the example project, an invented shop repository, and check actions. The store goes into `.rulegate/`, which git ignores. `rulegate check` exits 0 when the action is allowed and 2 when it is not. The last line reads the example's rule files by replaying a recorded model reply, with no key.
   ```sh
   cd examples/orchard/files
   rulegate init --rules ../graph.json
   rulegate check "rm data/orders/oct.csv"
   rulegate check "rm -rf node_modules"
   rulegate check "git push --force"
   rulegate health
   rulegate why migrations-append-only
   rulegate read --name orchard --home home --vocabulary ../vocabulary.json --replay ../recordings/read.json
   ```
3. Open the demo at https://tony-workbench.github.io/rulegate/web/, or serve it and open <http://127.0.0.1:8000/web/>:
   ```sh-server
   python -m http.server 8000 --bind 127.0.0.1
   ```
4. Install the `relate` command, which the extension, the `relate` queries, Neo4j, `rulegate mcp` and the agent skill need (steps 1 to 3 need only the Python package `relate-db`). Use Relate's installer (macOS or Linux) or Homebrew:
   ```sh-home
   curl -sSfL https://relatedb.ai/install.sh | bash
   brew install relatedb/tap/relate
   ```

## Where the data lives

- Your project: `.rulegate/graph` (`rulegate init` writes `.rulegate/.gitignore`, so git leaves the folder out; `RULEGATE_DB` moves it).
- The examples: `examples/orchard/store.rl` and `examples/clinic/store.rl`. With the `relate` command:

  ```sh-relate
  relate -d examples/orchard/store.rl --read-only --markdown "MATCH (r:Rule)-[:EXCEPTION_TO]->(general:Rule) RETURN r.text AS exception, general.text AS rule"
  relate -d examples/orchard/store.rl --read-only --markdown --param rule=never-delete-customer-data 'MATCH (r:Rule {id: $rule})-[:BECAUSE_OF]->(i:Incident) RETURN r.text AS rule, i.text AS why'
  relate -d examples/orchard/store.rl --read-only --markdown "MATCH (m:Meta) RETURN m.graph_json_sha256 AS built_from, m.nodes AS nodes, m.relationships AS relationships"
  ```

  `relate info -d examples/orchard/store.rl` shows what a store holds (output trimmed): the rule graph's 60 nodes and 104 relationships, and one `:Meta` node that records the SHA-256 of the `graph.json` the store was built from and those two counts. `scripts/build_stores.py` builds each store in a temporary file, opens it again read-only, checks its counts against the Meta node and only then moves it into place.

  ```text
  nodes (at checkpoint LSN 35): 61
  relationships (at checkpoint LSN 35): 104
  indexes: 14
  constraints: 8
  ```
- The orchard rule graph as markdown notes, readable on GitHub: [`examples/orchard/store-markdown/`](../examples/orchard/store-markdown/index.md). `python scripts/build_stores.py` rebuilds the stores and notes from each `graph.json`; a test checks that they still match.

## Check from the relate command

`relate-extension/rulegate-check` is a Relate command extension (it needs the `relate` command, step 4 of Setup and run). It decides an action against any Rulegate store, records nothing, and prints the decision rather than returning it as the exit code. Several actions are separated by ` ; `, because Relate turns line breaks into spaces ([options](commands.md#relate-run-rulegate-check)).

```sh-home
relate extension install rulegate-check --from relate-extension/rulegate-check
relate run rulegate-check "git rm -r data/orders" --root examples/orchard/files -d examples/orchard/store.rl
```

```text
BLOCK: delete.recursive data/orders | rule: Never delete customer or order data. Ask the owner.  [AGENTS.md:7] | why: An orders export was deleted during a cleanup and could not be rebuilt.
```

## Open it in Neo4j

`relate push` copies the rule graph into Neo4j 2025 or later (Neo4j 5 refuses its request format).
1. Put `NEO4J_AUTH=neo4j/<a password you choose>` in `~/neo4j-auth.env` and start Neo4j:
   ```sh-docker
   docker run -d --name rulegate-neo4j -p 127.0.0.1:7474:7474 -p 127.0.0.1:7687:7687 --env-file ~/neo4j-auth.env neo4j:latest
   ```
2. Write `~/neo4j.env` with `NEO4J_URI=http://localhost:7474`, `NEO4J_USERNAME=neo4j` and `NEO4J_PASSWORD=<the same password>`, then push. The script plans with `--dry-run` first, then pushes 61 nodes (the rule graph and its Meta node) and 104 relationships; pushing again changes nothing.
   ```sh-docker
   RELATE_TELEMETRY=off scripts/push_to_neo4j.sh ~/neo4j.env
   ```
3. Open http://localhost:7474 and run `MATCH p=(:Rule {id: 'backup-before-delete'})-[]-() RETURN p`:
   ![The backup-before-delete rule in Neo4j Browser](img/neo4j-browser.png)
4. The gate's Cypher runs unchanged on Neo4j and reaches the same decisions. This test checks that, and pulls the graph back with `relate pull`:
   ```sh-docker
   RULEGATE_NEO4J_ENV=~/neo4j.env pytest tests/test_neo4j_push.py
   ```

## Use it on your own repository

Run these in your repository's folder, with the environment above active.

1. Read your rule files (`AGENTS.md`, `CLAUDE.md`, `.agent/`, `.claude/` and the agent folders in your home folder) into a rule set. It needs a key:
   ```sh-key
   rulegate read
   ```
2. Load it, then add the hook and the MCP server to Claude Code (it shows the change and asks before writing):
   ```sh-key
   rulegate init --rules .rulegate/rules.json
   rulegate install --agent claude-code
   ```
   Or add them as a Claude Code plugin, inside Claude Code ([plugin details](commands.md#claude-code-plugin)):
   ```text
   /plugin marketplace add tony-workbench/rulegate
   /plugin install rulegate@rulegate
   ```
   Without the `rulegate` or `relate` command, or before `rulegate init`, the plugin's MCP server still starts; its one tool, `rulegate_status`, says what to install or run.
3. Turn a correction into a rule, written into the folder's `AGENTS.md` (needs a key):
   ```sh-key
   rulegate learn "Don't delete dist/. The deploy script ships whatever is in it."
   ```
4. Optional: give Claude Code Relate's own skill for writing Cypher (`relate skill remove --agent claude-code` takes it out):
   ```sh-home
   relate skill install --agent claude-code
   ```

## What if a rule were gone

`rulegate whatif` decides a list of tool calls (a `scenarios.json` file: sessions of steps) twice, with the rule and without it, inside one Relate transaction, then rolls the transaction back and checks that the store holds as many nodes and relationships as before:

```sh
cd examples/orchard/files
rulegate init --rules ../graph.json
rulegate whatif --without backup-before-delete --steps ../scenarios.json
```

```text
Without backup-before-delete, 7 of 60 tool calls are decided differently:
  cleanup #2              rm src/app.py                  DO FIRST -> ALLOW
  ...
Rolled back: the store holds 60 nodes and 104 relationships, as before.
```

The demo page has the same question as a button under each decision ("Without backup-before-delete?"). Relate's browser build has no transactions, so the page decides the samples on a throwaway copy of its graph.

## See the Cypher behind a decision

`rulegate check --show-cypher` prints, after the decision, every statement Relate ran for it: the file in `src/rulegate/queries/`, its parameters, how many rows came back and how long it took. `check` records the call while deciding it (so `backup && rm` counts the backup) and takes it out again, so the list ends with `gate/record` and `gate/forget_call`.

```sh
cd examples/orchard/files
rulegate check "git rm -r src" --show-cypher
```

## Check rule files in CI

Commit the rule set `rulegate read --out rulegate-rules.json` writes, then check it on every push. `rulegate health --rules FILE` loads it into a store in memory (no `rulegate init`), lists conflicts, rules replaced but still written down and rule lines that no longer match their file, `--sarif FILE` writes them for GitHub code scanning (each at the line of the rule file it is written in) and `--strict` exits 1 when there is any. Reading the rule files again needs a model, so CI checks the committed file.

```sh
rulegate health --rules examples/orchard/graph.json --root examples/orchard/files --sarif rulegate-health.sarif
```

- **GitHub Action** (`action.yml` in this repository):
  ```yaml
  permissions:
    contents: read
    security-events: write
  steps:
    - uses: actions/checkout@v7
    - uses: tony-workbench/rulegate@main
      with:
        rules: rulegate-rules.json
  ```
  This repository runs it on its own rule set (`docs/self/graph.json`) in CI.
- **pre-commit** (`.pre-commit-hooks.yaml`): add `- repo: https://github.com/tony-workbench/rulegate` with `rev: main` and the hook `rulegate-health`; it runs when `AGENTS.md`, `CLAUDE.md` or `rulegate-rules.json` changes.

## Verify everything

`bash scripts/verify.sh` runs every check CI runs, in one go and with no key: the tests (with the demo page in headless Chromium), the delete test against its committed table, the agent comparison replayed from its recordings, the demo's story and `bench/results.rl` rebuilt from them, the plain-Python oracle, this repository's own rule set, a what-if rollback, the README's numbers against the saved results, and a scan for committed keys. It ends with `ALL CHECKS PASSED (12)`. `SKIP_BROWSER=1` leaves out the browser tests.

## Browser demo

The same Python package and Cypher run in the page on Relate's WebAssembly build. It opens on a replay of one task from the agent comparison, the agent alone beside the agent with Rulegate, step by step and narrated (Sound on). Delete test shows every case per guard; Decide draws the walk that decided an action, from the action up its folders and kinds to the rule and the backup it needs; Health shows each problem in the rule set and what Rulegate misses; the Cypher button shows the statements Relate ran, and the line under each decision how many and how long. "Without this rule?" decides every sample again without the deciding rule, and Report downloads the session's decisions, rules and Cypher as Markdown. Live: https://tony-workbench.github.io/rulegate/web/ ([what each tab shows](design.md#the-demo-page)).

Links open the page on one exact state:

| Link | Opens |
|---|---|
| `?tab=decide`, `?tab=matrix`, `?tab=health` | That tab (the page opens on the replay otherwise) |
| `?step=5` | The replay at its 5th step |
| `?sample=a+backup+goes+stale/3` | A sample session up to its 3rd step, the earlier steps run first |
| `?cmd=git+rm+-r+src` | Decide, with that command checked |
| `?whatif=never-read-secrets` | Decide, with the samples that change without that rule |
| `?set=clinic` | The other example rule set |

## Safety

- The hook only denies a call or asks the owner; it never approves one. If it fails or takes over 20 s, it asks; its entries set a 30 s timeout and `"onFailure": "block"`.
- A backup counts only once it ran and worked, and only when the delete waits for it (`backup && rm`); `backup || true; rm`, `backup; rm` and a missing backup script do not count.
- A call is checked against the rule set of the folder it runs in and of every repository its paths reach; the strictest answer wins.
- The agent cannot change what checks it: `rulegate init`, edits to Claude Code's settings, turning the plugin off (`claude plugin disable` or `uninstall`), uninstalling Rulegate, writes under `~/.claude/plugins/` and any `relate` call that could write the store are asked about; read-only `relate` calls are allowed.
- If the rules a session was checked against disappear (`git stash --all`, `git clean -x`, `rm`), every later call there is asked about until they are back. A fresh clone that has no store yet is left alone.
- Secrets in a command are hidden before logging; keys come from environment variables only. [docs/design.md](design.md#safety) has the full list.

## API key and model

Only `rulegate read` and `rulegate learn` call a model. `read` sends the whole text of every rule file it reads (pass files as arguments to send only those); `learn` sends your correction, the last action and the rule vocabulary. `--record FILE` saves a reply and `--replay FILE` uses it with no key ([details](commands.md#reading-rule-files-with-a-model)).

Everything else stays on this machine. The store in `.rulegate/` holds the rules and the session history; `rm -r .rulegate` deletes both, and `rulegate init` starts again.

| Provider | `RULEGATE_PROVIDER` | Key variable | `RULEGATE_MODEL` |
|---|---|---|---|
| Gemini (default) | `gemini` | `GEMINI_API_KEY`, or `GOOGLE_API_KEY` | `gemini-4-hydrogen` unless set |
| Anthropic | `anthropic` | `ANTHROPIC_API_KEY` | required |
| Gemini through fal.ai | `fal` | `FAL_KEY` | `google/gemini-4-hydrogen` unless set |

With `fal`, `RULEGATE_SERVICE_TIER=flex` asks for the cheaper Flex tier.

## Test

```sh
pip install -e ".[test]"
python -m playwright install --only-shell chromium
pytest
```

The browser test opens the demo in headless Chromium and clicks every sample. The demo video, the run that needs a key and the fresh-clone check are in [docs/testing.md](testing.md).

## Reused work and AI use

- [Relate](https://github.com/relatedb/relate) (`relate-db` from PyPI; `@relate/relate-wasm` 1.5.0, Apache-2.0) and [Pyodide](https://github.com/pyodide/pyodide) 314.0.8 (MPL-2.0); both browser builds are copied into `web/vendor/`.
- Claude Code wrote most of the code and tests, from a plan and a scorecard written for this project. The rule sets in `examples/` and `bench/blind/` are invented.
- Only `rulegate read` and `rulegate learn` call a model; no model decides a tool call.

## Contributing

Issues are welcome. The [licence](../LICENSE) does not allow changed copies, so pull requests from outside are not taken. For the owner's own changes: run `pytest`, add a test that fails without the change, write each commit message as one sentence of at most 72 characters, and keep keys and real people's files out of the repository.

## Layout

| Path | What it holds |
|---|---|
| `src/rulegate/` | The package: `classify/` reads a tool call into actions, `gate.py` decides them, `queries/` holds every Cypher statement |
| `.claude-plugin/`, `hooks/`, `commands/`, `relate-extension/` | The Claude Code plugin and the Relate command extension |
| `examples/` | Two invented repositories (orchard, clinic) with rule files, rule sets, stores and recordings |
| `web/` | The browser demo |
| `bench/` | The delete test, the decision and search benchmarks, the agent comparison (and `results.rl`, the same runs as a graph) and the blind sets |
| `scripts/`, `tests/` | Store building, the oracle, `verify.sh`, the Neo4j push, the video; `pytest`, including the browser test |
| `action.yml`, `.pre-commit-hooks.yaml` | The rule-health check for CI and pre-commit |
| `docs/` | Design, commands, results, the delete test, search, testing; `docs/dev/` is the build log |
