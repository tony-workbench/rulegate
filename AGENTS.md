# Working on Rulegate

For anyone, person or coding agent, who changes this repository. Rulegate reads this
file too: the list under "Rules" is the rule set its own hook checks while it is worked on
(the hand-written reading is `docs/self/graph.json`; the rule lines keep their line numbers).

## Read first

1. `README.md`, `START_HERE.md` and `docs/guide.md`: what Rulegate does, how to check it and how to run it.
2. `docs/design.md`: the graph, how a decision is made, and the rule set format.
3. `docs/testing.md`: the checks beyond `pytest`.

## Checks for a change

1. A changed `examples/*/graph.json` or vocabulary needs `python scripts/build_stores.py` and `python web/build.py`; a changed `docs/self/vocabulary.json` needs `python scripts/self_rules.py`.
2. A change to how deletes are read needs `python -m bench.delete_matrix` (0 let through, 0 stopped for nothing).
3. `rulegate check` and `rulegate hook` write to the store they open, so point `RULEGATE_DB` at a copy, not at `examples/*/store.rl`.

The build log (plan, scorecard, test rounds) is in `docs/dev/`.

## Rules

- English only, in code, comments, docs and commit messages. Simple, direct words. Say each fact once.
- No rule about one project in code. Commands, path patterns, kinds and scopes are data in the graph.
- Never read a blind set's expected answers while changing code. See "Rules for measuring" in `docs/dev/plan.md`.
- Every decision type at least 95% correct on the newest blind set. Below that is not done.
- Keys come from environment variables only. Never write a key to a file, a recording, a log or test output, and never print one.
- The hook must never approve a tool call. It only denies or asks.
- Sample data is invented. Do not copy rules, paths or names from a real person's files.
- Run live model calls for real when a step needs them; save every reply so the result replays with no key.
- Automated browser checks run headless in a temporary profile.
- Run `pytest` before every commit.
- Commit as `tony-workbench <tony-workbench@users.noreply.github.com>`. Commit after each finished step with a one-sentence message of at most 72 characters that says what the repo gained.
- Do not change the repository's visibility or topics, or submit to Devpost. The owner does those.

## Set up

```sh
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -e ".[test]"
.venv/bin/python -m playwright install --only-shell chromium
brew install relatedb/tap/relate
.venv/bin/python -m pytest
```
