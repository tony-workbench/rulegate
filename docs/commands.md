# Commands

Every command but `read`, `init`, `install` and `health --rules` runs in a folder with a `.rulegate` folder in it or above it.

| Command | What it does | Options |
|---|---|---|
| `rulegate read [files]` | Reads rule files into a rule set (needs a key, or `--replay`) | `--root`, `--home`, `--name`, `--vocabulary`, `--out` (default `.rulegate/rules.json`), `--accept`, `--record FILE` or `--replay FILE` |
| `rulegate init --rules FILE` | Loads a rule set into `.rulegate/graph` | `--dir` (default: here) |
| `rulegate check COMMAND` | Decides a shell command and records nothing; exits 0 when allowed, 2 when not | `--tool Read\|Write\|Edit` (COMMAND is then a file path), `--describe` (COMMAND is plain words), `--session` (default `default`), `--show-cypher` (also print every statement Relate ran: file, parameters, rows, time) |
| `rulegate hook` | The Claude Code hook: reads the call as JSON on stdin; denies or asks, never approves. For a shell call it keeps a small marker in `rulegate-calls/` in the system's temporary folder, with the paths git does not track (up to 2000), which PostToolUse removes after recording the files and folders the call changed or made | |
| `rulegate health` | Lists conflicts, replaced rules still written down, rules with no reason, and places where the files and the graph disagree. A last section, not counted as a problem, lists commands of a kind a rule governs that are read as that kind only with a flag (`sed` only with `-i`), so you can see where the bare command is not caught | `--rules FILE` (check a rule set file in memory, no `.rulegate` needed), `--root` (the repository its rule lines are in, default: here), `--sarif FILE` (write the problems as SARIF 2.1.0 for GitHub code scanning), `--strict` (exit 1 when there is a problem) |
| `rulegate whatif --without RULE --steps FILE` | Decides every step of a scenarios file (sessions of steps, as in `examples/*/scenarios.json`) with the rule and without it, inside one transaction that is rolled back; prints the steps whose decision changes and checks that the store's counts are unchanged | `--without` again for more rules |
| `rulegate why RULE` | Where a rule came from and what it is tied to | |
| `rulegate log` | The actions checked so far | `--session` |
| `rulegate learn "CORRECTION"` | Turns a correction into a rule and writes it to the folder's `AGENTS.md` (needs a key, or `--replay`) | `--session`, `--link replaces\|exception\|both`, `--record FILE` or `--replay FILE` |
| `rulegate mcp` | The read-only MCP server over the same store (needs the `relate` command). Started by Claude Code with no `relate` command, no `.rulegate` folder or no store, it serves one tool, `rulegate_status`, that says what is missing; typed in a terminal, it prints that and exits | |
| `rulegate install --agent claude-code` | Adds the hook and the MCP server to the project's Claude Code settings, after showing the change | `--dir`, `--yes` |

## `relate run rulegate-check`

The extension decides an action against any Rulegate store. Relate opens the store; the extension reads the rules through Relate's read-only query tool and decides with Rulegate's own code, so the Rulegate environment must be active. It records nothing, so a backup earlier in the same command is not counted. Relate's exit code says only whether the run worked; use `rulegate check` when a script needs the decision as an exit code.

`--root` is the repository folder the store's rules are for (default: here), `--tool Read|Write|Edit` checks a file path instead of a command, and `--session` picks whose history counts (default `default`). `relate extension remove rulegate-check` takes it out.

Relate prints the extension's output on one line and turns line breaks into spaces, so the lines of one decision are joined with ` | ` and the decisions for several actions (`rm -rf node_modules && rm -rf src`) are separated by ` ; `.

## `rulegate read`

It finds every `AGENTS.md` and `CLAUDE.md` under the folder, the notes in `.agent/` and `.claude/`, and the agent folders in your home folder; pass files as arguments to read only those. A later rule that seems to contradict an earlier one is only proposed as replacing it; `--accept` takes the proposals. A line about how to work rather than which action to take, such as "write commit messages in English", is kept as a guide: `rulegate check` shows it with the decisions about its kinds, and it never blocks or asks. In the [guide's](guide.md#setup-and-run) replay of the example files, `--home home` stands for your home folder.

## Rule health in CI

`action.yml` is a GitHub Action that runs `rulegate health --rules` on a committed rule set and uploads the problems to code scanning; inputs `rules` (default `rulegate-rules.json`), `root`, `sarif`, `upload` (`true`) and `strict` (`false`). `.pre-commit-hooks.yaml` offers the hook `rulegate-health`, which runs `rulegate health --strict --rules rulegate-rules.json`. Examples are in the [guide](guide.md#check-rule-files-in-ci).

## Claude Code plugin

`/plugin marketplace add tony-workbench/rulegate` and `/plugin install rulegate@rulegate`, inside Claude Code, add the hook and the read-only MCP server in place of `rulegate install`. To try it from a local clone without the marketplace, start Claude Code with `claude --plugin-dir path/to/rulegate`. Tested with Claude Code 2.1.332.

- Its MCP server starts through `hooks/plugin_mcp.py` (with `python3`), which runs `rulegate mcp`. When `rulegate` is not on PATH it starts a server with one tool, `rulegate_status`, that says how to install Rulegate, so Claude Code shows no start failure. The hooks do not use it.
- It adds `/rulegate:check <command>`, which shows what Rulegate would decide about a command without running it.
- Its hook runs with `python3` and hands each call to the `rulegate` command, so start Claude Code with the Rulegate environment active (or install Rulegate with `pip install git+https://github.com/tony-workbench/rulegate`).
- It says nothing in a folder with no `.rulegate` (a fresh clone included, even when its `.gitignore` lists `.rulegate`), unless this session was checked against a rule set there that is now gone; then it asks. It asks about every call while a rule set is there but `rulegate` is not on PATH.
- It steps aside when this session's own settings already run `rulegate hook` for the call (see "Safety" in [design.md](design.md#safety)).

With the MCP server, or with read-only `relate` calls from the shell, the agent can read `.rulegate/graph`; with Relate's agent skill (`relate skill install --agent claude-code`, into `~/.claude/skills/relate`) it writes correct Cypher for those questions.

## This repository's own rules

`docs/self/graph.json` is the reading of this repository's `AGENTS.md` (the list under "Rules"), with the kinds and resources of `docs/self/vocabulary.json` copied in by `python scripts/self_rules.py`. To check work on Rulegate with its own rules, in a clone of it:

```sh
rulegate init --rules docs/self/graph.json
rulegate health
```

`rulegate health` then finds no problems: no place where `AGENTS.md` and the graph disagree, and every restriction has its reason recorded as an incident.

## Neo4j

`scripts/push_to_neo4j.sh` plans with `relate push --dry-run`, then pushes 165 rows: 61 nodes (21 Rule, 17 ActionKind, 7 Scope, 7 Incident, 4 Source, 4 ResourceKind, 1 Meta) and 104 relationships. Nodes merge on `id`, so pushing again changes nothing. The [guide's query](guide.md#open-it-in-neo4j) in Neo4j Browser shows the backup rule, the three rules that are exceptions to it, the incident behind it, its scope, the file it was stated in, the kind of action it governs and the backup it requires first. `tests/test_neo4j_push.py` checks every node and relationship, runs three actions through the gate on both stores, and pulls the graph back with `relate pull`.

## Reading rule files with a model

`--record FILE` saves the reply and `--replay FILE` uses a saved one with no key. A replay refuses a recording made from a different prompt.

One read is one model call. For the two example rule sets the prompt is 9,315 and 11,446 characters, and the saved replies from `gemini-4-hydrogen` are 11,657 and 18,141 characters: roughly 2,300 to 2,900 tokens in and 2,900 to 4,500 out at four characters a token, not the provider's own count. Replies are capped at 16,000 output tokens; a reply that reaches the cap (a thinking model spends part of it on thinking) is asked for once more with 48,000, and one cut off twice is an error rather than a half-read rule file.

When the model misreads a line, `rulegate read` says so instead of guessing. It prints a problem and leaves that rule out, or keeps the file's own words, when the reply:

- skips a rule line, or gives one twice
- changes a line's text
- uses an effect, action kind or folder the vocabulary does not have
- reads a "never" or "do not" line as guidance, which would block nothing

Nothing reaches the store until you run `rulegate init`, so read the problems and the rule set first. Later, `rulegate health` shows any place where the files and the graph disagree.

## Environment variables

| Variable | What it sets |
|---|---|
| `RULEGATE_PROVIDER`, `RULEGATE_MODEL` | The model provider and model (see [API key and model](guide.md#api-key-and-model)) |
| `GEMINI_API_KEY`, `GOOGLE_API_KEY`, `ANTHROPIC_API_KEY`, `FAL_KEY` | The key; never written anywhere |
| `RULEGATE_SERVICE_TIER` | With `fal`, the service tier to ask for, such as `flex` (half price, a little slower) |
| `RULEGATE_DB` | Where the store is, in place of `.rulegate/graph` under the project folder |
| `RULEGATE_MODEL_DIR` | Where the local text model is kept, in place of `~/.cache/rulegate/models` |
| `RULEGATE_MEANING=off` | Search runs without the local text model |
| `ELEVENLABS_API_KEY`, `RULEGATE_NARRATOR` | Only to record a narration line that has no clip yet (`scripts/voice.py`, the video); the key goes to api.elevenlabs.io only |
| `RULEGATE_VOICE` | The macOS `say` voice for a video line that has no clip and no ElevenLabs key (default Samantha) |
| `RULEGATE_HOOK_BUDGET` | Seconds `rulegate hook` may take before it stops and asks; less than the built-in 20, never more |
| `RULEGATE_HOOK_TIMEOUT` | Seconds the plugin's hook waits for `rulegate hook`; less than the built-in 25, never more |
| `RULEGATE_FAKE_MODEL=1` | Model calls are answered on this machine by a fake model, with no key (the dry run and the tests) |
| `RULEGATE_FAKE_FAULTS`, `RULEGATE_FAKE_TRANSCRIPT`, `RULEGATE_FAKE_VOICE` | With the fake model: which failures it gives (see `src/rulegate/fakemodel.py`), what it hears in audio, and tones in place of `say` |
| `NEO4J_URI`, `NEO4J_USERNAME`, `NEO4J_PASSWORD`, `NEO4J_DATABASE` | Where `scripts/push_to_neo4j.sh` copies the graph; the last one is optional |

## When something goes wrong

| What you see | What to do |
|---|---|
| `No .rulegate folder here.` | Run the command in the project folder, or run `rulegate init --rules <file>` there first. |
| `No key: set GEMINI_API_KEY or GOOGLE_API_KEY.` | Only `read` and `learn` need a key. Set it in the shell, or use `--replay` with a recording. |
| Every call is asked about | The store has no rules. Run `rulegate init --rules <file>`. |
| `Rulegate checked this session against the rules in ... and they are gone` | Something removed `.rulegate` after this session used it (`git stash --all`, `git clean -x`, `rm`). Put it back (`git stash pop`) or run `rulegate init --rules <file>` again. |
| `` `pytest -q \| tail -3` ran, but the pipe hid the exit code; run it without the pipe `` | The last commands only passed on output, so Rulegate cannot tell whether the run worked, and its output showed no passing summary. Run it again without the pipe, or with `set -o pipefail;` in front. |
| `... was recorded from a different prompt` | The files, the vocabulary or the instructions changed since the recording. Record again with `--record` and a key. |
| `The model stopped for this reason: ...` | The model refused, sent an empty reply or was cut off twice. Rulegate asks again up to three times, and waits and retries on a rate limit or a server error; if it still fails, run the command again later. |
| `storage locked` | Another Rulegate command held the store for more than six seconds. Run it again. |
| `... is not valid JSON; fix it by hand` from `install` | Your `.claude/settings.json` or `.mcp.json` could not be read. Nothing was written; fix the file and run `install` again. |
| `Plain-word search runs without the local text model: ...` from `init` | The model could not be downloaded or loaded. Search still works on words alone. Check the network, then run `init` again; for a broken download, delete the folder the message names first. |
| `rulegate mcp needs the relate command.` | The MCP server runs Relate's own `relate serve`. Install the `relate` command from [the Relate install steps](https://github.com/relatedb/relate#install), then run `rulegate mcp` again. The hook and the other `rulegate` commands work without it. |
