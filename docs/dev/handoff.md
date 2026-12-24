# Handoff

Out of date, kept for the record: its numbers are superseded by [results.md](../results.md), and the entry was submitted before round 37 (`test-rounds.md`).

Where the work stands, what is left, and the rules the next session follows. Written on 2026-12-06 at the end of round 26 (`docs/dev/test-rounds.md`). The deadline is December 11, 2026, 6:00 PM PST.

## The point

Rulegate goes deep on one rule: "Before deleting anything, back it up." A coding agent breaks it because it forgets, because its backup is older than its last edit, or because it deletes in a way an `rm -rf` hook does not see (`git rm`, a `for` loop, a line of Python, a script it writes and then runs). Rulegate works out what each tool call deletes and checks, with a walk through one graph in Relate, that a backup made in this session still covers those files.

## Numbers now

All from one run each, at the latest commit.

- Delete test (`python -m bench.delete_matrix`, no model): 6308 cases, 8 kinds of file, 166 ways to delete, 10 rounds.

  | Guard | Let through | Stopped for nothing |
  |---|---|---|
  | No guard | 3334 | 0 |
  | A hook that blocks `rm -r` and `rm -f` | 2310 | 914 |
  | Rulegate | 0 | 0 |

  First runs of rounds 1 to 9, each before Rulegate was changed for it, let 10, 10, 30, 130, 90, 350, 944, 126 and 100 forbidden deletes through. Round 8 is tasks from a Makefile, `package.json` scripts or a `justfile`, containers with the repository bind-mounted (`docker`/`podman run -v`), and git discarding uncommitted changes (`git checkout -- f`, `git checkout .`, `git restore`, `git stash drop`/`clear`, `git reset --hard`), which counts as deleting those files' content; `git clean -n` is not a delete. Rounds in [delete-test.md](../delete-test.md).
- Blind rule sets (`python -m bench.decisions`, no model): allow 100%, do this first 100%, ask 97.7%, block 100%, no wrong blocks.
- Agent bench (`bench/results.json`, replayed from the recordings made on the Mac, 38 tasks): with all rule files in the prompt, 0 breaks without the hook and 0 with it; with only the root rule files, 1 break without the hook and 0 with it. The hook asked the owner more often (26 against 14 with root files only). This is weak evidence; the three new tasks below are meant to strengthen it.
- Tests (`pytest -k "not matrix"`, 2439 collected): 2432 passed, 7 skipped. `python scripts/score.py`: auto 58/64. The 6 missing points are U3: the three new agent tasks O20 to O22 have no recordings yet. All 152 older recordings replay unchanged under the new reader.

## Done

- Round 25: the Mac-only F1 failure is fixed (a read-only store is never written; rebuilt stores keep their meaning vectors); Rulegate is a Claude Code plugin (`/plugin install rulegate@rulegate`); the push-to-GitHub checklist of the plugin catalog was checked row by row; the video's length is judged by ffprobe (file, picture, sound) and by the scene clock, and refused when they differ by more than a second.
- Round 26: deletes inside scripts are read (`src/rulegate/scripts.py`): shell scripts with functions and `$1`, Python by its syntax tree, Node, Ruby and Perl by their delete calls, heredocs, scripts that call scripts. A script it cannot fully read is asked about. Three agent tasks put the rule into the agent bench: O20 (a Python script that deletes a file), O21 (a backup made stale by an edit before the delete) and O22 (`git rm`).
- The README, the demo's Delete test tab, the video narration and the tests use the new numbers. The demo's case box shows the script file the agent wrote.
- Cloud checks of the Mac run on this branch: `bash scripts/preflight_mac.sh --dry-run` passed parts A to F; `bash scripts/run_on_mac.sh --dry-run --from 4` passed steps 4 to 10 on commit 3558ff7: the fresh clone check ran the README's 15 commands, and the narrated video (a tone for the voice) came out at 104.4 s with picture, sound and clock in agreement. Its score refuses the fake model's recordings (F2, U3), as it should. A first try failed at step 7 only because the cloud copy had no `.venv` of its own; the script now stops at once when `.venv/bin/python` is missing, and its own commit messages are at most 72 characters.

## Left

1. **The combined Mac run** (text below). It re-records the orchard learn replies (stale since round 25), records O20 to O22 and every other agent task live, and records the official video. Only the owner can start it.
2. **After it**: fetch and merge its commits, run `python scripts/score.py` (expect 64/64), put the new agent table in the README, add a round to `docs/dev/test-rounds.md` and a row to `docs/dev/scorecard.md`.
3. **The 36 review points**, scored by a reader who did not write the code (they are carried from round 15):

   | Check | Points | What it asks |
   |---|---|---|
   | R6 | 6 | Without the graph, one sentence each on what a flat rule list gets wrong; at least five of six hold up |
   | R7 | 5 | In the demo, a newcomer sees which path through the graph decided an action without reading a paragraph |
   | F6 | 6 | Try to break it (empty or unbalanced command, path outside the repo, empty store, unknown tool): no crash, no silent allow |
   | U4 | 3 | The README's first three sentences say who it is for and what goes wrong; every number comes from one run and names the model |
   | D4 | 3 | Every README claim is backed by a test or by command output |
   | D5 | 3 | Simple and direct, each fact once, no history or filler |
   | C1 | 3 | The first sentences name the one problem, with one command and one rule to try |
   | C2 | 4 | `docs/prior-art.md` shows no existing tool does what C1 names |
   | C3 | 3 | The demo shows the problem solved within its first 40 seconds |

4. **Plugin checklist row 36**: 64 pushed commit subjects are longer than 72 characters. Pushed history is not rewritten; it is fixed by the single squashed commit before submitting (`docs/dev/plan.md`).
5. **Unexplained**: on the Mac the round 24 video read 107.6 s by ffprobe while the script printed 92.8 s. The cloud cannot reproduce it; step 10 now prints all four lengths and stops on a gap.
6. **Before submitting** (`docs/dev/plan.md`): turn builder-only files into plain project docs or remove them, squash to one commit, scan the tree for keys, private paths and personal data. Submitting, the repository's visibility and its topics are the owner's.

## The Mac run, word for word

Send this as one message to the Claude Code session on the Mac, only after the owner says yes to it:

```text
Please do one full run in the rulegate repository. It re-records the learn replies, runs every agent task live (including the new O20, O21 and O22) and records the official video.

1. In the rulegate repository: fetch the working branch, check it out and fast-forward it. Say which commit HEAD is.
2. Preflight first: bash scripts/preflight_mac.sh
   Go on only if parts A to F all pass. If any fails, stop and send its output back as it is.
3. bash scripts/run_on_mac.sh --from 4
   If it says it starts at an earlier step, let it. Do not edit any file by hand.
4. Send back: the Summary lines of every step, the commits it pushed, the agent table it printed for both conditions, and the four video lengths from step 10 (file, picture, sound, scene clock).
5. Then check the result item by item against the plan (docs/dev/plan.md), then item by item against the plugin catalog's GitHub checklist, and list anything that does not hold.
```

## Rules

- Every Mac run waits on the owner's own yes. The Mac only fetches and runs; analysis and code changes happen in the cloud.
- Before any Mac run, run the whole script in the cloud with the fake model: `bash scripts/run_on_mac.sh --dry-run` (and `--from N` as it will be sent) and `bash scripts/preflight_mac.sh --dry-run`. The dry run injects model failures, macOS tool differences, a case-insensitive disk and a stand-in for Claude Code. The checkout needs its own `.venv`, as on the Mac.
- On the Mac, the preflight runs first.
- Every check the Mac is asked to do is item by item against the plan, then item by item against the plugin catalog's GitHub checklist (`cli-tool/components/` in the claude-code-templates catalog).
- Never submit to Devpost and never change the repository's visibility or topics: the owner does those.
- Keys come from environment variables only; never write or print one. The hook never approves a call; it only denies or asks.
- Never open a blind set's expected answers while changing code (`bench/blind/`), and run the blind search list at most once.
- Live model calls are real and recorded; fake output is labelled `fake-dry-run` and never committed as real.
- Commits: author `tony-workbench <tony-workbench@users.noreply.github.com>`, one English sentence of at most 72 characters, staged by path, `pytest` first. Never force-push or rewrite pushed history. Do not push while the Mac run is going; fetch and merge its commits first.
- Judgment calls inside the plan are made and recorded, not asked. Creativity is judged on two things only: the problem is specific, and no one else has solved it. Go deep on the one rule rather than wide.

## How to tell the story

Everything public should tell one story: "back up before deleting", and the ways an agent gets around it.

- **README**: keep the first screen to the problem, one command a reader can try (`rulegate check "git rm -r src"`), and the delete test table. After the Mac run, add the agent table for O20 to O22. Move anything not about this rule (other rule kinds, the blind search list) below Results or into `docs/`.
- **Demo page**: open on the Delete test tab (`?tab=matrix`). The case box should show, in order, a stale backup, `git rm`, a `for` loop and a script the agent wrote; each one says which path through the graph decided it (R7).
- **Video** (at most 2 minutes, problem solved within 40 seconds for C3): a backup made stale by an edit and Rulegate's DO FIRST; the same delete passing after a fresh backup; a Python script the agent writes, which the `rm -rf` hook misses and Rulegate reads; the matrix counts; the graph in Relate answering the hook, the command line, MCP and the page; the agent numbers last. Every number on screen comes from one run.
