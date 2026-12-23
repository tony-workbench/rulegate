# Plan

What is left to build, in order, and when each step counts as done. The target is full marks on every line of `docs/dev/scorecard.md`.

## How to work through it

1. Run `python scripts/score.py`. It prints the points earned per criterion and every check that fails.
2. Take the first unfinished step below. Do not skip ahead: later steps lean on earlier ones.
3. Build it with tests. A step is done only when its "done when" list is true and `pytest` passes.
4. Run `python scripts/score.py` again and add one line to `docs/dev/test-rounds.md`: what changed, what the numbers were before and after.
5. After every second step, do the review in `docs/dev/scorecard.md` ("Review") and fix what it finds before going on.

## Rules for measuring

- Scenario sets under `examples/*/scenarios.json` are for building. Sets under `bench/blind/` are for measuring only.
- Never read a blind set's expected answers while changing code or rules. Run a blind set once per round, after the code is frozen for that round. When a blind set has been used to guide a fix, it becomes a building set; write a new blind set.
- Every decision type (`allow`, `do_first`, `ask`, `block`) must be at least 95% correct on the newest blind set, and wrong blocks at most 5%. A type below that is not finished, even if the total is high.
- Do not fix a miss by adding a special case for that one command or path. Fix the data model or the ranking, then check that the building sets still pass.
- A case that is rare in the test data is not unimportant. If a kind of action has fewer than five blind steps, write more.
- All numbers shown together must come from one run. State the model used next to every number that needed a model.

## Steps

### 1. A second rule set and wider scenarios

The orchard set was written alongside the code, so it proves little on its own.

- Add `examples/clinic/` (a different kind of project: a data pipeline with patient records, notebooks, a shared cluster). At least 25 rules, three folder levels, two replaced rules, three exceptions, one planted conflict, one `require_first` chain two steps long.
- Add scenarios until both sets together have at least 60 steps, and every decision type has at least 10.
- Cover the shell forms agents really emit: `cd x && cmd`, `bash -c "..."`, `xargs rm`, `find ... -delete`, `git -C dir push`, pipes, `sudo`, quoted paths with spaces, `~`, `..`, absolute paths outside the repo. Decide the right answer for each first, then make the code agree.
- Done when: both sets pass; `rulegate health` reports exactly the planted problems in each.

### 2. Read real rule files (`reader.py`)

- Input: paths to `AGENTS.md`, `CLAUDE.md`, memory notes, nested `AGENTS.md` files in folders. Output: the structure `store.load()` takes, with `Source` file and line for every rule.
- The model's job per rule: effect, kinds governed, scope, resource kinds, prerequisite, and its links to other rules (exception, replacement). The folder a file sits in gives the default scope. A later-dated rule that contradicts an earlier one is proposed as a replacement, not applied silently: `rulegate read` prints proposed links and `--accept` writes them.
- Provider and model come from `RULEGATE_PROVIDER` and `RULEGATE_MODEL`; the key from the provider's usual environment variable. Default: Gemini, `gemini-4-hydrogen`. No key is ever written to a file or printed.
- Every model reply is saved under `examples/<set>/recordings/`. `rulegate read --replay` rebuilds the graph from the recordings with no key.
- Add `examples/orchard/files/` and `examples/clinic/files/`: the rule sets written as the Markdown files a team would really have. Reading them must give the same decisions as the hand-written `graph.json` on every scenario.
- Done when: `tests/test_reader.py` passes using replay; a live run on both sets reaches at least 95% of scenario steps correct; the README says where the key goes.

### 3. Plain-word search (`search.py`)

- Full-text index on `Rule.text` and on `ActionKind` descriptions; a vector index on both. Vectors come from a small local model (no key) and are stored on the nodes; sample stores ship with vectors already computed.
- `kinds_for(text)`: one Cypher statement, vector `SEARCH` and full-text `SEARCH` fused by reciprocal rank inside `CALL () { ... UNION ALL ... }`.
- `rules_for(text, scope)`: the same search, then the scope walk from `gate.APPLICABLE` in the same statement, so a hit that does not reach this scope is dropped by the graph, not by a score cut-off.
- Use it in two places: `rulegate check --describe "wipe the build output and push"` for actions given in words, and as the fallback when `classify/` matches no command pattern (an unknown command with a known verb in it gets `ask`, with the candidate kinds shown, not a silent `allow`).
- Done when: `tests/test_search.py` passes; on a blind list of 40 action descriptions the right kind is in the top 3 for at least 95%.

### 4. Learn from a correction (`learn.py`)

- `rulegate learn "never touch the staging database from here"`: the model drafts the rule; the code creates the `Rule`, an `Incident` linked to the session's last action, the edges, and runs the health checks for the new rule only.
- If the new rule conflicts with an existing one, show both and ask which of three links to add: replaces, exception to, or leave both and always ask.
- Write the rule back as one line in the right rule file (`AGENTS.md` at that scope), so the graph and the files do not drift. `rulegate health` gains a check: a rule in the graph with no line in its source file, and the reverse.
- Done when: `tests/test_learn.py` passes with a recorded reply; the next `rulegate check` of the same action gives the new decision.

### 5. Browser demo (`web/`)

Judges should be able to try it with nothing installed.

- A static page under `web/`, published with GitHub Pages. It loads `@relate/relate-wasm`, creates an in-memory store, and runs the same load statements and the same `gate.py` Cypher. Keep the Cypher in `src/rulegate/queries/*.cypher` and have both Python and the page read those files, so there is one copy.
- Left: a list of sample tool calls to click, and a box to type a command. Middle: the decision in large type with the rule text and reason. Right: the part of the graph that decided it, drawn as nodes and edges, with the winning path highlighted and set-aside rules greyed.
- A second tab: the health report, with each problem drawn as the two rules and the missing edge between them.
- Show, do not explain: short labels, no paragraphs. The page must read well at 1280x720 for the video.
- Done when: `tests/test_web.py` opens the page headless, clicks every sample, and gets the decisions `scenarios.json` expects.

### 6. Measure usefulness (`bench/`)

- `bench/blind/`: two new rule sets with scenarios, written without looking at the code, at least 100 steps in total. `python -m bench.decisions` reports correct decisions per type and wrong blocks.
- `bench/agent/`: the same tasks given to an agent twice, once with the rule files pasted into its prompt, once with the same files plus the Rulegate hook. Count rule breaks per run (an action the expected answers say must not happen), tasks finished, and extra steps. At least 30 tasks, including ones where the rule that matters is in a nested folder file, was replaced, has an exception, or needs a prerequisite that has gone stale.
- Record every model call. `python -m bench.agent --replay` reproduces the table with no key. Results go to `bench/results.json`, which `scripts/score.py` reads.
- Done when: every decision type is at least 95% on the blind sets; the hook run breaks at most 5% as many rules as the plain run and finishes at least as many tasks; the README shows the table from one run with the model named.

### 7. Agent wiring

- `rulegate install --agent claude-code`: adds the `PreToolUse` hook to the project's `.claude/settings.json` (shows the change and asks before writing).
- `rulegate mcp`: starts `relate serve --mcp stdio --read-only` on the project's store, plus three named questions an agent can ask without writing Cypher: which rules cover this path, why does this rule exist, what is wrong with the rule set.
- Use Rulegate on this repository: write `AGENTS.md` rules into `.rulegate/` for this repo and keep the hook on while building.
- Done when: a recorded Claude Code session shows a denied call, the agent doing the prerequisite, and the retried call passing.

### 8. README and first-run check

- README order: what it is in two sentences, the result table, what you need, numbered steps to the first decision (at most three commands, no key), the browser demo link, how to use it on your own repo, where the key goes and which model, the test command, links to `docs/design.md` and `docs/dev/test-rounds.md`. Every command shown must be run by `scripts/fresh_clone_check.sh`.
- State which Relate features are used (embedded Python, Cypher path walks, full-text and vector search, MCP server, browser build) and which AI tools were used to build it.
- `scripts/fresh_clone_check.sh`: clones the repo into a temporary folder, makes a new environment, and runs every README command.
- Done when: the script passes on a machine state with no `.rulegate` folder and no key set.

### 9. Video (at most 2 minutes)

- One story, in this order: an agent about to delete an order export is stopped, with the reason; it is told to back up first, does, and passes; it reviews, edits a file, tries to push, and is told the review is stale; two rules disagree and it asks; `health` shows the conflict as two nodes with a missing edge; the result table.
- Animated graph from the browser demo, not a terminal recording. The decision part gets the most time. Burned-in subtitles. Short narration lines. No dates on screen.
- Check the narration by transcribing the finished audio.

### 10. Submission

- Before submitting: delete `AGENTS.md`'s build instructions that only matter to the builder, `docs/dev/plan.md` and `docs/dev/scorecard.md`, or rewrite them as plain project docs; squash to one commit; scan the tree for keys, private paths and personal data.
- Public repo, topic `relate` (and the challenge's own topic), PolyForm Strict 1.0.0 `LICENSE`.
- Devpost: title, what it does and why it is useful, repo link, setup steps, video or demo link, the list of Relate features, third-party tools and AI tools used.
