#!/usr/bin/env bash
# One command that checks everything the README and START_HERE.md claim, with no key and no network:
#
#   bash scripts/verify.sh                 # about 10 minutes on a laptop
#   SKIP_BROWSER=1 bash scripts/verify.sh  # without the headless-browser tests of the demo page
#   SKIP_TESTS=1 bash scripts/verify.sh    # without pytest (CI runs it in its own jobs)
#
# Run it from the repository, in the environment from the README (pip install -e ".[test]").
# Each check prints PASS or FAIL; the last line says how many passed.
# No -e: check() looks at each exit code itself, prints the log and stops at the first failure.
set -uo pipefail
if [ $# -gt 0 ]; then
  case "$1" in
    -h|--help) sed -n '2,/^[^#]/s/^# \{0,1\}//p' "$0"; exit 0 ;;
    *) echo "unknown option $1" >&2; exit 2 ;;
  esac
fi
cd "$(dirname "$0")/.." || exit 1
export RELATE_TELEMETRY=off
unset GEMINI_API_KEY GOOGLE_API_KEY ANTHROPIC_API_KEY FAL_KEY RULEGATE_DB || true
log="$(mktemp)"
work="$(mktemp -d)"
trap 'rm -rf "$log" "$work"' EXIT
passed=0

check() {
  local name="$1"; shift
  local began=$SECONDS
  if "$@" >"$log" 2>&1; then
    passed=$((passed + 1))
    printf 'PASS  %-62s %4ss  %s\n' "$name" "$((SECONDS - began))" "$(tail -n 1 "$log" | cut -c1-70)"
  else
    printf 'FAIL  %s\n' "$name"
    tail -n 25 "$log"
    exit 1
  fi
}

tests() {
  if [ -n "${SKIP_TESTS:-}" ]; then echo "skipped: SKIP_TESTS is set"; return 0; fi
  if [ -n "${SKIP_BROWSER:-}" ]; then python -m pytest -q --ignore tests/test_web.py; else python -m pytest -q; fi
}

delete_test() { python -m bench.delete_matrix && git diff --exit-code -- bench/delete_matrix.json; }
story() { python scripts/export_story.py && git diff --exit-code -- web/story.json; }
stores() { python -m pytest -q tests/test_stores.py tests/test_readonly_queries.py; }

whatif() {
  ( cd "$work" && rulegate init --rules "$OLDPWD/examples/orchard/graph.json" >/dev/null &&
    rulegate whatif --without backup-before-delete --steps "$OLDPWD/examples/orchard/scenarios.json" ) | tee "$work/whatif.txt"
  grep -q "^Rolled back: the store holds 60 nodes and 104 relationships, as before.$" "$work/whatif.txt"
}

secrets() {
  if git grep -nIE '(sk-ant-[A-Za-z0-9_-]{20,}|AIza[0-9A-Za-z_-]{30,}|ghp_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}|xox[abps]-[A-Za-z0-9-]{20,}|-----BEGIN [A-Z ]*PRIVATE KEY-----)'; then
    echo "a key-shaped string is committed"; return 1
  fi
  echo "no key-shaped strings in tracked files"
}

check "the relate command (release 1.5)" bash -c 'relate --version | head -n 1 | grep "v1.5"'
check "pytest (every test; the demo page in headless Chromium)" tests
check "the example stores match graph.json; reads are reads" stores
check "delete test: 0 let through, 0 stopped for nothing" delete_test
check "agent comparison replays from its recordings" python -m bench.agent --check
check "the demo's story rebuilds from the recordings" story
check "bench/results.rl rebuilds from the recordings" python scripts/export_bench_store.py --check
check "a plain-Python oracle agrees with every Cypher walk" python scripts/oracle.py
check "this repository's own rule set is healthy" rulegate health --rules docs/self/graph.json --strict
check "whatif rolls back to the same store" whatif
check "README numbers equal the saved results" python -m pytest -q tests/test_readme_numbers.py
check "no keys committed" secrets
echo "ALL CHECKS PASSED ($passed)"
