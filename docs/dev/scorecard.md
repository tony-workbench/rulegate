# Scorecard

How to score this project against the challenge's judging criteria, and how to review it. Use it after every second step of `docs/dev/plan.md` and before submission.

## How to score

1. Run `python scripts/score.py`. It runs every check marked **auto** and prints the points earned.
2. Score every check marked **review** yourself. Give the points only if you can show the evidence the check asks for. No partial points.
3. Add a row to the log at the bottom: date-free round number, points per criterion, the three lowest checks.
4. The next work is whatever fixes the failed check worth the most points. If two are equal, take the one in the heavier criterion.

A check that passes only because the test was loosened does not count. If you changed a test or an expected answer to make a check pass, say so in the log row and explain why the old expectation was wrong.

## The criteria

### Relate and connected context (30)

| # | Check | Type | Points |
|---|---|---|---|
| R1 | The decision is made by a graph query over the scope tree and the kind tree; scenario tests pass | auto | 5 |
| R2 | From a new folder, three commands with no key give a first decision | auto | 3 |
| R3 | `relate serve --mcp stdio --read-only` answers a question over the same store | auto | 3 |
| R4 | Plain-word search uses full-text and vector search in one Cypher statement and then the scope walk (`tests/test_search.py`) | auto | 3 |
| R5 | The browser demo runs Relate in the page and gives the expected decision for every sample (`tests/test_web.py`) | auto | 5 |
| R6 | Take away the graph: for each of scope reach, kind reach, exceptions and replacement, stale prerequisites, cause tracing, and conflict finding, write one sentence on what a flat rule list would get wrong. At least five of six must hold up | review | 6 |
| R7 | In the demo, a person who has never seen the project can see which path through the graph decided an action, without reading a paragraph | review | 5 |

### Functionality and completeness (25)

| # | Check | Type | Points |
|---|---|---|---|
| F1 | All tests pass; at least 60 scenario steps over at least two rule sets; each decision type has at least 10 | auto | 5 |
| F2 | Rule files are read into a graph; replay needs no key (`tests/test_reader.py`) | auto | 4 |
| F3 | A correction becomes a rule tied to its incident, and changes the next decision (`tests/test_learn.py`) | auto | 4 |
| F4 | The hook answers in Claude Code's format and never approves a call | auto | 3 |
| F5 | `health` finds exactly the planted problems in every rule set | auto | 3 |
| F6 | Try to break it: empty command, command with unbalanced quotes, path outside the repo, a store with no rules, a rule file with no rules, an unknown tool name. No crash, and no silent `allow` where a rule should have applied | review | 6 |

### Usefulness (20)

| # | Check | Type | Points |
|---|---|---|---|
| U1 | On the blind sets, every decision type is at least 95% correct, over at least 100 steps (`bench/results.json`) | auto | 8 |
| U2 | Wrong blocks on the blind sets are at most 5% | auto | 3 |
| U3 | With the hook, an agent breaks at most 5% as many rules as without it and finishes at least as many tasks; replay needs no key | auto | 6 |
| U4 | The README's first three sentences say who it is for and what goes wrong without it; every number shown comes from one run and names the model | review | 3 |

### Documentation and reproducibility (15)

| # | Check | Type | Points |
|---|---|---|---|
| D1 | README has: what it is, what you need, numbered steps, where the key goes and which model, the test command | auto | 4 |
| D2 | `scripts/fresh_clone_check.sh` runs every README command from a clean clone | auto | 3 |
| D3 | PolyForm Strict 1.0.0 `LICENSE`; no absolute local paths, keys or personal data in the tree | auto | 2 |
| D4 | Every claim in the README is backed by a test or by command output you just ran. List each claim and its backing | review | 3 |
| D5 | The text is simple and direct, says each fact once, and has no history or filler | review | 3 |

### Creativity (10)

| # | Check | Type | Points |
|---|---|---|---|
| C1 | Specific: the README's first sentences name the one problem it solves, with one command and one rule a reader can try | review | 3 |
| C2 | No one else has solved it: `docs/prior-art.md` checks the existing tools from their own docs, and the closest ones by reading their code or running them, and none does what C1 names | review | 4 |
| C3 | The demo shows that problem being solved within its first 40 seconds | review | 3 |

The owner set these two tests for creativity on 2026-12-06 (specific, and not solved by anyone else) and asked for C1 to C3 to be rewritten to them.

## Review

Do this as a reader who did not write the code.

1. **Code.** Read every changed file. Look for: a rule about one project hiding in code instead of data; a decision path with no test; a query that would be slow on 2,000 rules; an error swallowed into `allow`.
2. **Safety.** The hook must never output an approval. No key in any file, recording, log or test output: search the tree and the recordings for the key's first eight characters by hash, not by printing it. `rulegate install` must show its change and ask.
3. **Tests.** For each feature in the README, name the test. For each blind set, confirm from git history that its expected answers were not read during the round.
4. **Docs.** Run the README top to bottom in a new folder. Fix any step that needed something the README did not say.
5. **Screens.** Open the browser demo at 1280x720. Look for repeated text, the same thing said twice, flat hierarchy, long sentences. Fix before anyone else sees it.
6. **Contest rules.** Check `docs/dev/plan.md` step 10 against the official rules again.

Write what you found and what you fixed in the log row.

## Log

| Round | Relate /30 | Function /25 | Useful /20 | Docs /15 | Creative /10 | Total | Lowest checks |
|---|---|---|---|---|---|---|---|
| 8 | 27 | 12 | 14 | 12 | 4 | 69 | F1 F2 F3 U3 (live model run on the Mac), R4 (search needs a local embedding model), C2 C3 (video), D2 (fresh clone runs pytest, which needs the recordings) |
| 9 | 30 | 16 | 14 | 6 | 10 | 76 | F1 F2 U3 D2 D4 (the reader and agent recordings are older than the prompt; only a Mac run with the key re-records them), D5 (the README still says a second blind search run is to come). Fixed this round: F6 (folders above the repo, broken files), U4 (model named beside each model number). Review found and fixed: a whole-repo delete above the root passing after a backup; README steps run at the repo root mixing the repo's own AGENTS.md into `health`; MCP column cut off and Health tab left selected in the video. |
| 10 | 30 | 16 | 14 | 9 | 10 | 79 | F1 F2 U3 D2 D4 (the reader and agent recordings are older than the prompt; only a Mac run with the key re-records them). Fixed this round: D5 (no promise of a later run), U4 (opening says what goes wrong without it again). Review found and fixed: a `..` after a symbolic link got past the check (`ord/../../db/migrations/...` edited a migration, `rm -rf ord/../../.rulegate` deleted the store); a link made earlier in the same call was not followed; duplicate ids, a misspelt status, globs as text and commands with no `argv` loaded and stopped nothing; a second init kept links the file had dropped; a described delete answered ask where a backup comes first. |
| 11 | 30 | 16 | 14 | 9 | 8 | 77 | Creative scored by the owner's two tests (2026-12-06): the problem is specific (3), and no one else has solved it (4, with sources), and the demo shows it within 40 seconds (3). The C1–C3 rows above are not changed yet: changing them waits on the owner. Specific 3: the README opening names one command and one rule. Not solved elsewhere 2 of 4: `docs/prior-art.md` checks 17 tools; reading rule files into checks, citing file and line, and turning a correction into a rule already exist; not found anywhere: a folder's own rule applied when a parent folder is deleted from the root, and a first step (a backup) that must cover the deleted files and not be stale. Only 2 because hookify's and ruleproof's READMEs could not be read and rulecop's and agent-ruler's docs say nothing on nested files or parent deletes. Demo 3: the cloud render shows it at 0–42 s; the release video waits on the Mac. Still low: F1 F2 U3 D2 D4 (recordings older than the prompt). |
| 12 | 30 | 16 | 14 | 9 | 9 | 78 | C1 to C3 rewritten to the owner's two creativity tests, at his request. C1 3: the README opening names one problem, one command (`rm -rf db`) and one rule. C2 4: `docs/prior-art.md` now also reads the four closest tools' code and runs three of them; rulecop, ruleproof and hookify let `rm -rf db` through with the rule in `db/migrations/AGENTS.md`, agent-ruler does not read that file, and none checks that a backup covers the deleted files and is current. ruleproof comes closest: it reads nested files, but its folder rule catches a shell delete only in the diff afterwards. C3 2: the cloud test render shows it at 0 to 42 s, but the release video from the real page is not recorded yet. Still low: F1 F2 U3 D2 D4 (recordings older than the prompt), C3 (video). |
| 13 | 30 | 16 | 14 | 9 | 9 | 78 | The Mac run's two findings are fixed in the cloud: a path through a linked folder outside the repository (`/tmp` to `/private/tmp`) no longer counts as two actions, and search reads a description that is a command as a command. How the search list stays blind: the first blind list has been run twice (totals only) and is retired for the record; a new one, `bench/blind/descriptions-2.json`, was written by a writer who saw only the kind ids and meanings, it was not opened while changing the code, and it will be run once. Tuning used only the 200-item building list (96.5% top three, words alone). Still low: F1 F2 U3 D2 D4 (recordings older than the prompt) and C3 (video), all waiting on the next Mac run. |
| 14 | 30 | 16 | 14 | 9 | 9 | 78 | The Mac run of 3a4a96f met plain-word search on the new blind list, run once (95.0% top three). The whole Mac script now runs end to end in the cloud with a fake model that injects every model failure (`--dry-run`), and the run that stopped on the Mac now records the failed turn and goes on. Fixed from the dry run: a case-insensitive disk let `rm -rf DB/Migrations` miss its rules. Still low: F1 F2 U3 D2 D4 (recordings older than the prompt) and C3 (video), waiting on the next Mac run. |
| 15 | 30 | 16 | 14 | 9 | 9 | 78 | No score moved: this round explains the four failed steps of the Mac run of e75db7a and closes each gap in the cloud (see test-rounds 23). The Mac script is now checked three ways before it runs: the dry run, a rehearsal of six scenes that copy what went wrong (a resume with stale outputs, a failing step 8, an agent that tests first, a disk that ignores case), and a two-minute preflight on the Mac itself. Still low: F1 F2 U3 D2 D4 (recordings older than the prompt) and C3 (video), waiting on the next Mac run. |
| 16 | 30 | 25 | 14 | 12 | 9 | 90 | Review scores are carried from round 15; F1 F2 D2 now pass after the Mac run. U3 is 0 again: the delete test (test-rounds 24) made the reader read `sh script.sh`, `for` loops and `$HOME/x/*` correctly, which changes what 9 of the 152 recorded agent runs saw, so they must be re-recorded live on the Mac. Still low: U3, C3 (video), and the review checks not yet rescored. |
| 17 | 30 | 25 | 20 | 12 | 9 | 96 | Auto 64/64; review scores carried from round 16. U3 passes after the Mac run of cd75d39, but weakly: no agent broke a rule with or without the hook, and the hook asked the owner more often (19 against 15). F1's Mac-only failure is fixed (test-rounds 25). Still low: U3's evidence, C3 (video to re-record on the Mac), and the review checks not yet rescored by a reader who did not write the code. |
| 18 | 30 | 25 | 14 | 12 | 9 | 90 | Auto 58/64 until the Mac run: U3 has no recordings yet for the three new delete tasks (O20 to O22); the 152 older ones replay unchanged. The delete test gained a fourth round (deletes inside scripts the agent writes) and Rulegate now gets all 1932 cases right with no needless stops (test-rounds 26). Still low: U3 until the Mac records the new tasks, C3 (video to re-record), and the review checks not yet rescored by a reader who did not write the code. |
