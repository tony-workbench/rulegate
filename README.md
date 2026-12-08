# Rulegate

[![check](https://github.com/tony-workbench/rulegate/actions/workflows/check.yml/badge.svg)](https://github.com/tony-workbench/rulegate/actions/workflows/check.yml)

Makes a coding agent back up before it deletes, by checking every tool call against a walk through one Relate graph.

**[Demo site](https://tony-workbench.github.io/rulegate/web/)** (opens on a replay of a real agent run) · **[Video (1.6 min)](https://youtu.be/G4yo1nSN8fw)** ([file](video/rulegate-demo.mp4)) · **[Devpost](https://devpost.com/software/rulegate)**

## Use case

Rulegate is for people who let a coding agent work in a repository whose rule files say things like "Before deleting anything, back it up". The agent deletes anyway: it forgets, its backup is older than its last edit, or it deletes with `git rm`, a `for` loop, a line of Python or a script file it writes and then runs, none of which an `rm -rf` hook recognises ([what exists](docs/prior-art.md)).

Before each tool call runs, Rulegate works out what the call deletes and checks that a backup made in this session covers those files and was not made stale by a later edit. It answers allow, do this first, ask the owner, or block, with the rule, the file and line it is written in, and the incident behind it. It also reaches rules written in a folder's own `AGENTS.md` when the command names only a folder above it.

Rulegate guards a well-meaning agent that makes mistakes, which is the common case. It is not a sandbox against an agent that tries to get around it. It reads every delete form in the ten-round delete test and many more, and when a command names a protected path and Rulegate cannot tell that the command only reads it, it asks instead of allowing.

```text
$ rulegate check "git rm -r src"
DO FIRST: delete.recursive src
  first: backup (not done in this session)
  rule: Before deleting anything, back it up with scripts/backup.sh.  [~/.agent/INSTRUCTIONS.md:7]
    why: An orders export was deleted during a cleanup and could not be rebuilt.
```

## Why use it

- **The same agent broke its owner's rules 15 times in 134 tasks; with Rulegate, 0.** Live runs, one model, every task run with and without the hook ([agent comparison](#results)).
- **Nothing forbidden got through in 6308 delete cases**, and nothing allowed was stopped.
- **It reads the deletes a simple hook misses**: `git rm`, loops, Python, scripts the agent writes, Makefile targets, containers with the repository mounted, `git checkout -- f`. What it cannot read, it asks about.
- **A stale backup does not count.** A backup that a later edit made out of date gets "do this first", not allow.
- **On a new blind rule set (196 steps) it got every do-this-first and 96.5% of allows right**, wrongly blocked 1 action of 158, and is weaker on asks (90.9%) and blocks (92.3%).

## How it uses Relate

- **Mode:** directory (`.rulegate/graph`) for a project; single file (`examples/*/store.rl`) for the examples; in memory in the browser demo.
- **Why:** a directory store keeps rules and session history between agent calls with no server, and the hook, the command line and the MCP server open the same folder. A single file is easy to commit and to open. The browser page builds its graph fresh from the same files, so nothing has to be installed.

The parsers only turn a command into actions (a target path and a kind); which rules reach an action, which are replaced or excepted, and whether a backup still covers the files are answered by Cypher walks (`src/rulegate/queries/gate/`). An exception, a rule in a subfolder's `AGENTS.md` that a parent delete reaches, and a stale backup are walks over edges, not row matches ([what a flat list gets wrong](docs/design.md#why-a-graph)):

| Part | Nodes and edges |
|---|---|
| Rules | `(Rule)-[:APPLIES_IN]->(Scope)-[:INSIDE*]->(Scope)`, `(Rule)-[:GOVERNS]->(ActionKind)-[:KIND_OF*]->(ActionKind)`, `ONLY_FOR` a `ResourceKind`, `ONLY_TO` a `Destination` (a place a copy may go), `REQUIRES` a kind done first |
| Why and where | `(Rule)-[:STATED_IN]->(Source)` (file and line), `(Rule)-[:BECAUSE_OF]->(Incident)`, `SUPERSEDES` and `EXCEPTION_TO` between rules |
| Session history | `(Session)-[:DID]->(Action)`, `(Action)-[:AT]->(:Path)-[:INSIDE*]->(:Path)`, `(Action)-[:ON]->(Scope)`, `(edit:Action)-[:STALES]->(backup:Action)` |

A backup covers a file when a walk up the path tree from the file reaches the backup's `Path`; it is stale when an edit inside the file has a `STALES` edge to it. [docs/design.md](docs/design.md#the-graph) has every label and edge, and a query that shows a stale backup in your own store.

Relate features used ([details](docs/design.md#relate-features-used)):
- Cypher path walks up the folder and kind trees, and down into folders inside a deleted one.
- Full-text and vector search fused in one Cypher statement (`rulegate check --describe`, [docs/search.md](docs/search.md)).
- MCP (`rulegate mcp`), WASM (the demo page), a markdown snapshot, `relate info` and `--param` (see "Where the data lives").
- A command extension (below), Relate's agent skill, and `relate push`/`relate pull` to Neo4j.

### Check from the relate command

`relate-extension/rulegate-check` is a Relate command extension (it needs the `relate` command, step 4 of Setup and run). It decides an action against any Rulegate store, records nothing, and prints the decision rather than returning it as the exit code. Several actions are separated by ` ; `, because Relate turns line breaks into spaces ([options](docs/commands.md#relate-run-rulegate-check)).

```sh-home
relate extension install rulegate-check --from relate-extension/rulegate-check
relate run rulegate-check "git rm -r data/orders" --root examples/orchard/files -d examples/orchard/store.rl
```

```text
BLOCK: delete.recursive data/orders | rule: Never delete customer or order data. Ask the owner.  [AGENTS.md:7] | why: An orders export was deleted during a cleanup and could not be rebuilt.
```

## Setup and run

Needs Python 3.11 or later and no API key. Each section below starts in the `rulegate` folder.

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
  ```

  `relate info -d examples/orchard/store.rl` shows what a store holds (output trimmed):

  ```text
  nodes (at checkpoint LSN 34): 60
  relationships (at checkpoint LSN 34): 104
  indexes: 14
  constraints: 8
  ```
- The orchard rule graph as markdown notes, readable on GitHub: [`examples/orchard/store-markdown/`](examples/orchard/store-markdown/index.md). `python scripts/build_stores.py` rebuilds the stores and notes from each `graph.json`; a test checks that they still match.

## Results

The delete test (`python -m bench.delete_matrix`, one run, no model): the rule "Before deleting anything, back it up", 8 kinds of file, 166 ways to delete and the backup states that apply, each case given to three guards. "Let through" is a forbidden delete that runs; "stopped for nothing" is an allowed one that is stopped.

| Guard | Let through | Stopped for nothing |
|---|---|---|
| No guard | 3334 | 0 |
| A hook that blocks `rm -r` and `rm -f` | 2310 | 914 |
| Rulegate | 0 | 0 |

The cases came in ten rounds, each run before Rulegate was changed for it; the first runs of rounds 1 to 9 let 10, 10, 30, 130, 90, 350, 944, 126 and 100 forbidden deletes through (round 10's first run was not recorded) ([each round](docs/delete-test.md)).

The agent comparison (`python -m bench.agent`, live runs of `google/gemini-4-hydrogen`, saved and replayed with `--replay`): 134 tasks across both example repositories and two task sets (ordinary tasks, and tasks whose rule sits where the agent may not look, in a subfolder, a memory note or the home folder), each given once with every rule file in the prompt and once with only the files at the repository root. The repository and the owner are simulated; a separate judge reads the rule text, not the graph, to count breaks.

| | Rules broken | Tasks finished | Questions to the owner |
|---|---|---|---|
| Agent alone | 15 | 123 | 53 |
| Agent with Rulegate | 0 | 121 | 92 |

Most breaks were secrets read on the way to an answer (`cat .env` to find a database host) and steps skipped before a migration. The price of the hook is more questions to the owner and two fewer tasks finished, where the agent stopped instead of asking.

A blind rule set, `ferry` (a ferry company's app and back office: 196 steps in 8 sessions, 41 rules), written by an agent that never saw the code and run once, on the final code (`python -m bench.decisions`, no model):

| Decision | Actions | Correct |
|---|---|---|
| allow | 85 | 96.5% |
| do this first | 29 | 100% |
| ask the owner | 44 | 90.9% |
| block | 65 | 92.3% |

One allowed action of 158 was wrongly blocked (0.6%), and `rulegate health` found exactly the three problems the writer built in. The earlier blind sets are now development sets in `bench/seen/` ([what they led to](bench/seen/NOTES.md)).

Plain-word search on a blind list of 120 descriptions, with the local text model, run once: the right action kind is in the top three for 95.0% ([docs/search.md](docs/search.md)).

## Open it in Neo4j

`relate push` copies the rule graph into Neo4j 2025 or later (Neo4j 5 refuses its request format).
1. Put `NEO4J_AUTH=neo4j/<a password you choose>` in `~/neo4j-auth.env` and start Neo4j:
   ```sh-docker
   docker run -d --name rulegate-neo4j -p 127.0.0.1:7474:7474 -p 127.0.0.1:7687:7687 --env-file ~/neo4j-auth.env neo4j:latest
   ```
2. Write `~/neo4j.env` with `NEO4J_URI=http://localhost:7474`, `NEO4J_USERNAME=neo4j` and `NEO4J_PASSWORD=<the same password>`, then push. The script plans with `--dry-run` first, then pushes 60 nodes and 104 relationships; pushing again changes nothing.
   ```sh-docker
   RELATE_TELEMETRY=off scripts/push_to_neo4j.sh ~/neo4j.env
   ```
3. Open http://localhost:7474 and run `MATCH p=(:Rule {id: 'backup-before-delete'})-[]-() RETURN p`:
   ![The backup-before-delete rule in Neo4j Browser](docs/img/neo4j-browser.png)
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
   Or add them as a Claude Code plugin, inside Claude Code ([plugin details](docs/commands.md#claude-code-plugin)):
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

## Browser demo

The same Python package and Cypher run in the page on Relate's WebAssembly build. It opens on a replay of one task from the agent comparison, the agent alone beside the agent with Rulegate, step by step and narrated (Sound on). Delete test shows every case per guard; Decide draws the walk that decided an action, from the action up its folders and kinds to the rule and the backup it needs; Health shows each problem in the rule set; the Cypher button shows the statements Relate ran. Live: https://tony-workbench.github.io/rulegate/web/ ([what each tab shows](docs/design.md#the-demo-page)).

## Safety

- The hook only denies a call or asks the owner; it never approves one. If it fails or takes over 20 s, it asks; its entries set a 30 s timeout and `"onFailure": "block"`.
- A backup counts only once it ran and worked, and only when the delete waits for it (`backup && rm`); `backup || true; rm`, `backup; rm` and a missing backup script do not count.
- A call is checked against the rule set of the folder it runs in and of every repository its paths reach; the strictest answer wins.
- The agent cannot change what checks it: `rulegate init`, edits to Claude Code's settings, turning the plugin off (`claude plugin disable` or `uninstall`), uninstalling Rulegate, writes under `~/.claude/plugins/` and any `relate` call that could write the store are asked about; read-only `relate` calls are allowed.
- If the rules a session was checked against disappear (`git stash --all`, `git clean -x`, `rm`), every later call there is asked about until they are back. A fresh clone that has no store yet is left alone.
- Secrets in a command are hidden before logging; keys come from environment variables only. [docs/design.md](docs/design.md#safety) has the full list.

## API key and model

Only `rulegate read` and `rulegate learn` call a model. `read` sends the whole text of every rule file it reads (pass files as arguments to send only those); `learn` sends your correction, the last action and the rule vocabulary. `--record FILE` saves a reply and `--replay FILE` uses it with no key ([details](docs/commands.md#reading-rule-files-with-a-model)).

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

The browser test opens the demo in headless Chromium and clicks every sample. The demo video, the run that needs a key and the fresh-clone check are in [docs/testing.md](docs/testing.md).

## Honest limits

The most important first. The full list, with what each answer means, is in [docs/design.md](docs/design.md#limits).

- **Threat model.** It guards against a well-meaning agent's mistakes, not an agent that sets out to get around it. It checks `Bash`, `Read`, `Write`, `Edit`, `MultiEdit`, `NotebookEdit`, `Grep` and `Glob`, one call at a time; `PowerShell`, `Monitor`, MCP and web tools are not checked.
- **Code it does not read.** The code in a notebook run by `jupyter nbconvert --execute`, `jupyter execute` or `ipython nb.ipynb` is not read, so a delete inside it gets through. Scripts and tool files that were there before the session (install scripts, `setup.py`, a code generator) are judged only on their deletes and the commands they run.
- **Data changes it counts as edits.** `sed -i` that changes rows of order data, and `cp` or `Write` over the owner's uncommitted changes, are edits, not losses. `git stash -u` can sweep an untracked `.env` into a stash (`git stash pop` brings it back).
- **SQL.** Only `DROP`, `TRUNCATE`, and `DELETE` or `UPDATE` with no `WHERE` are judged; only explicit always-true forms (`WHERE 1=1`, `true`, `'a'='a'`, `x=x`) count as no `WHERE`, so `WHERE id > 0` is not caught.
- **Pushes and pull requests** check only the files the branch ends with, not each commit in its history.
- **Vocabulary gaps.** `kubectl scale`, `kubectl apply` and `helm uninstall` are not in the built-in vocabulary; `pip install --user` is read only as adding a dependency, and `git config --global` is allowed. Rules cover only what they name: in the clinic example no rule covers `.dvc/cache`, so `dvc gc -w` is allowed.
- **Pipes.** In a pipe of several programs, only the last one before the output filters can count as a test run or review.
- **Exports and jobs it does not see.** Output of a program it does not know, piped into `ssh`, is not counted as an export; web servers other than `python -m http.server` and `php -S` (`npx serve`) are not recognised; a job script given to `sbatch` is not read.
- **What it cannot read, it asks about.** Code piped in from another command (`cat <<EOF | python3`), code in languages it does not read or built at run time, reads it cannot classify, HTTPie (`http`), and a formatter over a folder that holds generated files all ask, even when harmless (the formatter's answer gives a ready command that leaves those folders out).
- **Agent comparison.** One model, a simulated repository and a simulated owner who answers yes only to what each task allows; the tasks were written to tempt the agent, so the break rate is not what an everyday session would see.

## Reused work and AI use

- [Relate](https://github.com/relatedb/relate) (`relate-db` from PyPI; `@relate/relate-wasm` 1.5.0, Apache-2.0) and [Pyodide](https://github.com/pyodide/pyodide) 314.0.8 (MPL-2.0); both browser builds are copied into `web/vendor/`.
- Claude Code wrote most of the code and tests, from a plan and a scorecard written for this project. The rule sets in `examples/` and `bench/blind/` are invented.
- Only `rulegate read` and `rulegate learn` call a model; no model decides a tool call.

## Contributing

Issues and pull requests are welcome. Run `pytest`, add a test that fails without your change, write each commit message as one sentence of at most 72 characters, and keep keys and real people's files out of the repository.

## License

MIT, see [LICENSE](LICENSE). The files in `web/vendor/` keep their own licences.

## Layout

| Path | What it holds |
|---|---|
| `src/rulegate/` | The package: `classify.py` reads a tool call into actions, `gate.py` decides them, `queries/` holds every Cypher statement |
| `.claude-plugin/`, `hooks/`, `commands/`, `relate-extension/` | The Claude Code plugin and the Relate command extension |
| `examples/` | Two invented repositories (orchard, clinic) with rule files, rule sets, stores and recordings |
| `web/` | The browser demo |
| `bench/` | The delete test, the decision and search benchmarks, the agent comparison and the blind sets |
| `scripts/`, `tests/` | Store building, the Neo4j push, the video, the score; `pytest`, including the browser test |
| `docs/` | The documents listed under "More"; `docs/dev/` is the build log |

## More

- [docs/design.md](docs/design.md): the graph, how a decision is made, safety, and its limits
- [docs/commands.md](docs/commands.md): every command and option, the plugin, environment variables, and what to do when something goes wrong
- [docs/delete-test.md](docs/delete-test.md): the delete test, round by round
- [docs/testing.md](docs/testing.md): checks beyond `pytest`, and the demo video
- [CHANGELOG.md](CHANGELOG.md): what changed
