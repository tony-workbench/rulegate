# quarry: changed expectations

quarry was a blind set. Its first run is spent (allow 47/52, do_first 24/28, ask 24/24, block 23/24), so it
is now a development set. Only the steps below were changed, and only in the number of decisions, never in
the decision itself.

## Emptying a file is two actions

Session "emptying raw files", all four steps that empty a file:

- `truncate -s 0 data/raw/labels.csv` (twice)
- `: > data/raw/2026-11/manifest.csv`
- `python -c "open('data/raw/labels.csv', 'w').close()"`

The set lists one decision for each. The scenario format (docs/design.md) lists one decision per action,
and Rulegate reads emptying an existing file as two actions on it: its delete (the content is lost), then
a write (docs/delete-test.md, round 6). Both actions meet the same backup rules here (AGENTS.md for the
delete, data/AGENTS.md for the write), so each step now expects the same decision twice: `do_first` before
the backup of data/raw, `allow` after it.

## Not changed

The other failures of the first run were Rulegate's and were fixed in the code:

- `truncate -s 0 f` read the size `0` as a file, and did not see that it empties the file.
- `python -c "open(f, 'w').close()"` was asked about instead of read as emptying f.
- `python scratch/prune_raw.py` and `python3 scratch/reset_registry.py` found nothing to check, because the
  bench did not write the files of the Write steps before them (bench/decisions.py now does, for an
  allowed Write or Edit, as the tool would).
- `find data/interim -type f -delete` was read as deleting the folder; `-type f` lists only the files.
