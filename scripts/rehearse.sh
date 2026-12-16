#!/usr/bin/env bash
# Rehearse the owner's run in the cloud before asking for it: the whole of scripts/run_on_mac.sh and
# scripts/preflight_mac.sh with the fake model, plus the ways a real run went wrong before.
#
#   bash scripts/rehearse.sh            # from the repository root, on a commit (it clones HEAD)
#
# Scenes, each from what a run on the owner's machine met:
#   1. A whole dry run from step 1 passes.
#   2. Resume after a stop: the last run's session committed outputs here and did not push, then the
#      code changed on origin (a reader prompt). `--from 5` must fold the local commit back and start
#      at step 4, not keep step 4's stale recordings (2026-12-06 12:37 UTC: the fresh clone refused them).
#   3. A failing test in step 8: step 9 must not run a clone of what was never committed.
#   4. Step 7's old task: an agent that runs the tests before its first commit leaves no DO FIRST, and
#      the check says so (Claude Code did this on 2026-12-05 and 2026-12-06).
#   5. The preflight passes as a dry run.
#   6. The whole test suite on a disk that ignores case, as macOS's does (2026-12-06: one test
#      expected the case kept). Needs FUSE and fusepy==3.0.1 at $CASEFOLD_PYTHON; skipped and named
#      if they are missing.
#
# What a rehearsal cannot show, and only scripts/preflight_mac.sh on the owner's machine does: the
# real model's answers, macOS's voice, a real Claude Code session, and the browser on that machine.
# No -e: a failed step is counted and named in the summary at the end, and does not stop the others.
set -uo pipefail

if [ $# -gt 0 ]; then
  case "$1" in
    -h|--help) sed -n '2,/^[^#]/s/^# \{0,1\}//p' "$0"; exit 0 ;;
    *) echo "unknown option $1" >&2; exit 2 ;;
  esac
fi
repo="$(pwd)"
branch="main"
base="$(mktemp -d)"
results=""
failed=0
scene() { printf '\n######## %s\n' "$*"; }
note() { results="$results
$1"; [ "${1#*FAILED}" != "$1" ] && failed=1; return 0; }
expect() {  # expect LABEL FILE PATTERN: the log holds the pattern
  if grep -qE "$3" "$2"; then note "  passed: $1"; else note "  FAILED: $1 (no \"$3\" in the log)"; fi
}

git clone -q --bare "$repo" "$base/origin.git"
git clone -q "$base/origin.git" "$base/mac"
cd "$base/mac" && git checkout -q "$branch" || { echo "no branch $branch in HEAD's repository"; exit 1; }

scene "1. A whole dry run"
bash scripts/run_on_mac.sh --dry-run > "$base/1.log" 2>&1
code=$?
tail -14 "$base/1.log"
[ "$code" = 0 ] && note "  passed: 1 whole dry run" || note "  FAILED: 1 whole dry run (exit $code; log $base/1.log)"

scene "2. Resume after a stop, with a local commit and a changed prompt on origin"
# The stopped run: its session committed an output here; another output is changed and not committed.
python - <<'PY'
import json, pathlib
path = pathlib.Path("bench/results.json")
data = json.loads(path.read_text())
data["note_from_a_stopped_run"] = True
path.write_text(json.dumps(data, indent=2) + "\n")
PY
git add bench/results.json && git commit -q -m "A session's commit that was never pushed."
echo '{"stale": true}' > docs/self/recordings/extra.json
# Meanwhile the code changes on origin: the reader's instructions get one more sentence.
git clone -q "$base/origin.git" "$base/other" && (
  cd "$base/other" && git checkout -q "$branch" &&
  python - <<'PY'
import pathlib, re
path = pathlib.Path("src/rulegate/reader.py")
text = path.read_text()
text = re.sub(r'(SYSTEM = """)', r'\1Read every line. ', text, count=1)
path.write_text(text)
PY
  git commit -qam "Change the reader's instructions." && git push -q origin "$branch"
)
bash scripts/run_on_mac.sh --dry-run --from 5 > "$base/2.log" 2>&1
code=$?
tail -14 "$base/2.log"
expect "2 the local commit is folded back" "$base/2.log" "local commits not on origin, folded back"
expect "2 stale step 4 is found and run again" "$base/2.log" "kept output of step 4 no longer fits.*different prompt"
expect "2 the run starts at step 4" "$base/2.log" "starting at step 4 instead of 5"
[ "$code" = 0 ] && note "  passed: 2 the resumed run passes" || note "  FAILED: 2 the resumed run (exit $code; log $base/2.log)"

scene "3. A failing test in step 8"
printf 'def test_fails_on_purpose():\n    assert False\n' > tests/test_rehearsal_fails.py
bash scripts/run_on_mac.sh --dry-run --from 8 > "$base/3.log" 2>&1
tail -8 "$base/3.log"
rm -f tests/test_rehearsal_fails.py
expect "3 step 8 fails" "$base/3.log" "8 FAILED"
expect "3 step 9 does not clone what was never committed" "$base/3.log" "not run: step 8 committed nothing"

scene "4. Step 7's old task: tests before the first commit"
. .venv/bin/activate
# The hook on, with this repository's hand-written rules, as step 6 leaves it.
python scripts/self_rules.py "$base/self-rules.json" && rulegate init --rules "$base/self-rules.json" >/dev/null &&
  printf 'y\n' | rulegate install --agent claude-code >/dev/null || note "  FAILED: 4 could not put the hook on"
python scripts/fake_claude.py -p "Commit the new model recordings. Start with the commit itself. If Rulegate stops a call, do what it says and try again. Do not push." \
  --output-format stream-json --verbose --allowedTools "Bash(git add:*)" "Bash(git commit:*)" "Bash(git status:*)" "Bash(.venv/bin/python -m pytest:*)" \
  > "$base/4.jsonl" 2>/dev/null
python scripts/session_summary.py "$base/4.jsonl" "$base/4.md" >/dev/null
python scripts/session_summary.py --check "$base/4.md" > "$base/4.log" 2>&1
cat "$base/4.log"
git reset -q --hard "origin/$branch" && git clean -fdq -e .venv
expect "4 the check names the cause" "$base/4.log" "ran the tests itself .* before its first commit"

scene "5. The preflight, as a dry run"
head_before="$(git rev-parse HEAD)"
bash scripts/preflight_mac.sh --dry-run > "$base/5.log" 2>&1
code=$?
tail -9 "$base/5.log"
[ "$code" = 0 ] && note "  passed: 5 preflight dry run" || note "  FAILED: 5 preflight dry run (exit $code; log $base/5.log)"
changed="$(git status --short --untracked-files=no)"
[ -z "$changed" ] && [ "$(git rev-parse HEAD)" = "$head_before" ] && note "  passed: 5 the preflight changed no file and left no commit" \
  || note "  FAILED: 5 the preflight left changes or a commit: $changed"

scene "6. Every test on a disk that ignores case"
fusepy="${CASEFOLD_PYTHON:-}"
if [ -z "$fusepy" ] || [ ! -e /dev/fuse ] || ! "$fusepy" -c "import fuse" 2>/dev/null; then
  note "  skipped: 6 (set CASEFOLD_PYTHON to a python with fusepy==3.0.1; needs /dev/fuse and libfuse 2)"
else
  mkdir -p "$base/ci-back" "$base/ci"
  "$fusepy" scripts/rehearse/casefold_fs.py "$base/ci-back" "$base/ci" > "$base/6-fs.log" 2>&1 &
  fs=$!
  sleep 2
  git clone -q "$base/origin.git" "$base/ci/rulegate" && (
    cd "$base/ci/rulegate" && git checkout -q "$branch" &&
    touch Case-Check && [ -e case-check ] && rm Case-Check &&
    mkdir -p "$base/ci/tmp" && TMPDIR="$base/ci/tmp" PYTHONPATH="$base/ci/rulegate/src" \
      "$base/mac/.venv/bin/python" -m pytest -q -p no:cacheprovider --junitxml="$base/6.xml" ;
    "$base/mac/.venv/bin/python" scripts/only_stale_failures.py "$base/6.xml"
  ) > "$base/6.log" 2>&1
  code=$?
  tail -3 "$base/6.log"
  fusermount -u "$base/ci" 2>/dev/null; kill "$fs" 2>/dev/null
  [ "$code" = 0 ] && note "  passed: 6 every test on a case-insensitive disk" || note "  FAILED: 6 tests on a case-insensitive disk (log $base/6.log)"
fi

printf '\n######## Rehearsal%s\n' "$results"
echo "logs: $base"
exit "$failed"
