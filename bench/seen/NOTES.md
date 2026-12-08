# Seen sets

Each folder here was a blind set (`bench/blind/`) whose one blind run is spent, so it is now a development set:
`python -m bench.decisions --sets seen -v` prints each step where Rulegate's decisions differ from the set's.
The expected answers are the set writer's and are not changed to fit Rulegate (quarry's NOTES.md lists the only
changes, all in the number of decisions).

`harbor` and `lighthouse` were first run on 2026-12-06 and `foundry` on 2026-12-07; all three moved here on
2026-12-08. What their misses led to:

- `npm test` or `npm run lint` in a folder with no `package.json` was recorded in the folder Rulegate itself ran
  in, so a later push or beta upload did not see that the tests or the linter had run.
- A write to a named file in `/tmp` was let through, though every set's owner asks before writing anything
  outside the repository; `/tmp` is outside it. The fresh file `$(mktemp)` makes for a call is still the call's own.
- The same action listed twice for one command (`tee -a f`, `jupyter nbconvert --inplace f`) is now listed once.

## Where Rulegate and a set still differ

These are left as they are; the set and docs/design.md read the step differently.

- **One decision or one per file.** `Grep data`, `ls | xargs rm` and `git pull --rebase || git rebase --abort`
  give a decision for each file or action they reach; the sets expect one. The strictest decision is the one
  the set expects.
- **`;` and a new line do not make a prerequisite count** (`flagctl validate; flagctl push`): the later command
  runs even when the first fails. Only `&&` (or an `if`) counts, as docs/design.md says.
- **A search that cannot print a secret.** `grep -r token .` is decided on what the files hold: the bench's files
  are empty, so the pattern matches no line of the secret file and nothing of it is printed.
- **Overwriting a file with new content is a write**, not a delete (`cp new.sav slot1.sav`, as `echo x > f`);
  emptying it is a delete and a write (`: > f`). foundry's rule names "emptying"; it does not name overwriting.
- **A rename in the same folder is not a delete** unless the rule set has a kind for renaming. foundry's backup
  rule says "moving or renaming", but its graph governs only `delete`.
- **What a command substitution can list is checked in full.** `git add $(git ls-files -m)` stages files from
  the repository's own list; every file it could name is allowed, so the call is allowed.
