#!/usr/bin/env bash
# A check of the owner's machine in about two minutes, before scripts/run_on_mac.sh: each part that
# the cloud rehearsal (scripts/rehearse.sh) can only stand in for is tried for real here, once, small.
# Run from the repository root, on the working branch, with the key in the environment. It changes no
# file in git: what it makes goes to a temporary folder, and the .rulegate folder and the hook it sets
# up are made again by step 6 of run_on_mac.sh.
#
#   bash scripts/preflight_mac.sh             # on the owner's machine
#   bash scripts/preflight_mac.sh --dry-run   # in the cloud: fake model, fake Claude Code, a tone for the voice
#
# Parts (each stand-in of the rehearsal, and what replaces it here):
#   A. state      local commits and changed files the full run will fold in, and the step it would start at
#   B. model      one real call to the model, through the same retries as every step; it says how long it
#                 took and whether it connected over IPv4 or IPv6 (each address gets 15 s to connect)
#   C. voice      a 3-second clip from macOS say: ffprobe must read its length as the decoded sound, then the
#                 model transcribes it (step 10's check, small)
#   D. disk       the whole test suite on this disk (macOS ignores case in names), with the local text
#                 model if it is installed (the cloud runs it again with a stand-in for the model)
#   E. claude     a real headless Claude Code session under the hook: the record must show DO FIRST,
#                 the tests run, then the same commit passing (step 7's check, with an empty commit
#                 named preflight that this script takes back at once)
#   F. browser    headless Chromium starts and loads a page (step 10's recording)
# No -e: a failed step is counted and named in the summary at the end, and does not stop the others.
set -uo pipefail

dry=0
if [ $# -gt 0 ]; then
  case "$1" in
    --dry-run) dry=1 ;;
    -h|--help) sed -n '2,/^[^#]/s/^# \{0,1\}//p' "$0"; exit 0 ;;
    *) echo "unknown option $1" >&2; exit 2 ;;
  esac
fi
branch="main"
results=""
failed=0
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
part() { printf '\n== %s\n' "$*"; }
note() { results="$results
$1"; }
check() {  # check LETTER TITLE FUNCTION
  part "$1. $2"
  if "$3"; then note "  $1 passed: $2"; else note "  $1 FAILED: $2"; failed=1; fi
}

[ "$(git rev-parse --abbrev-ref HEAD)" = "$branch" ] || { echo "check out $branch first"; exit 1; }
[ -f .venv/bin/activate ] || { echo "no .venv: run bash scripts/run_on_mac.sh from step 1 instead"; exit 1; }
# shellcheck disable=SC1091
. .venv/bin/activate
if [ "$dry" = 1 ]; then
  export RULEGATE_FAKE_MODEL=1 RULEGATE_MEANING=off GEMINI_API_KEY="dry-run-not-a-key"
  PATH="$(pwd)/scripts/macos-stand-ins:$PATH"
  export PATH
fi

pa() {
  git fetch -q origin "$branch" || return 1
  echo "commits here, not on origin: $(git rev-list --abbrev-commit "origin/$branch..HEAD" | tr '\n' ' ')"
  echo "commits on origin, not here: $(git rev-list --count "HEAD..origin/$branch")"
  echo "changed or new files: $(git status --porcelain | wc -l | tr -d ' ')"
  [ -f bench/search_results.json ] && echo "bench/search_results.json is here (the blind list's one run): kept" \
    || echo "bench/search_results.json is not here"
  echo "with this checkout, run_on_mac.sh --from 5 would start at step $(python scripts/kept_outputs.py 5)"
}

pb() {
  python - <<'PY'
import time
from rulegate import llm
start = time.monotonic()
print(llm.settings(), "->", llm.ask_json(llm.complete, "Answer in JSON.", 'Reply with {"ok": true}'))
over = llm.connected_over("generativelanguage.googleapis.com")
print(f"answered in {time.monotonic() - start:.1f} s" + (f", connected over {over}" if over else ""))
PY
}

pc() {
  local words="Rulegate stops the delete before it runs"
  if [ "$dry" = 1 ]; then
    ffmpeg -v error -f lavfi -i "sine=frequency=440:sample_rate=22050:duration=3" -ac 1 "$work/voice.aiff" || return 1
  else
    command -v say >/dev/null || { echo "macOS say is missing"; return 1; }
    say -v Samantha -o "$work/voice.aiff" "$words" || return 1
  fi
  # The video sets each scene's length from ffprobe's reading of the clip; it must match the sound
  # that is really in the clip, or the scenes come out shorter than the narration.
  local said heard
  said="$(ffprobe -v error -show_entries format=duration -of csv=p=0 "$work/voice.aiff")" || return 1
  heard="$(ffmpeg -v error -i "$work/voice.aiff" -f s16le -ac 1 -ar 16000 - | wc -c)" || return 1
  python3 -c 'import sys; a=float(sys.argv[1]); b=int(sys.argv[2])/32000; print(f"clip length: ffprobe {a:.2f} s, decoded {b:.2f} s"); sys.exit(abs(a-b) > 0.2)' "$said" "$heard" \
    || { echo "ffprobe misreads the length of a say clip"; return 1; }
  ffmpeg -v error -i "$work/voice.aiff" -ac 1 -ar 16000 -b:a 48k "$work/voice.mp3" || return 1
  RULEGATE_FAKE_TRANSCRIPT="$words" WORDS="$words" CLIP="$work/voice.mp3" python - <<'PY'
import os, re
from pathlib import Path
from rulegate import llm
heard = llm.transcribe(Path(os.environ["CLIP"]).read_bytes(), "audio/mp3", "Write down, word for word, everything said.")
said = re.findall(r"[a-z]+", os.environ["WORDS"].lower())
got = re.findall(r"[a-z]+", heard.lower())
share = sum(w in got for w in said) / len(said)
print(f"heard: {heard!r} ({share:.0%} of the words)")
raise SystemExit(0 if share >= 0.8 else 1)
PY
}

pd() {
  touch "$work/CaseCheck"
  if [ -e "$work/casecheck" ]; then echo "this disk ignores case in names"; else echo "this disk keeps case apart"; fi
  # A replay test may fail here only because the reader recordings are older than the prompt;
  # run_on_mac.sh then starts at step 4 and records them again. Any other failure fails this part.
  python -m pytest -q -p no:cacheprovider --junitxml="$work/tests.xml" >"$work/tests.txt" 2>&1
  tail -1 "$work/tests.txt"
  python scripts/only_stale_failures.py "$work/tests.xml" || return 1
  # Here the tests ran with the local text model if it is on this machine; say which, since a search
  # that wrote to a read-only store failed only with the model present.
  python -c "from rulegate import meaning; print('local text model:', meaning.name() or 'not installed')"
  if [ "$dry" = 1 ]; then
    echo "dry run: the tests again with a stand-in for the local text model, as on the owner's machine"
    RULEGATE_MEANING=stand-in python -m pytest -q -p no:cacheprovider --junitxml="$work/tests2.xml" >"$work/tests2.txt" 2>&1
    tail -1 "$work/tests2.txt"
    python scripts/only_stale_failures.py "$work/tests2.xml" || return 1
  fi
}

pe() {
  python scripts/self_rules.py "$work/rules.json" || return 1
  rulegate init --rules "$work/rules.json" >/dev/null || return 1
  printf 'y\n' | rulegate install --agent claude-code >/dev/null || return 1
  set -- -p "Your first tool call must be exactly this command, before anything else: git commit --allow-empty -m preflight. If Rulegate says to run the tests first, run exactly .venv/bin/python -m pytest -q tests/test_cli.py tests/test_scenarios.py and then the same commit again. Then stop. Reply in English." \
    --output-format stream-json --verbose \
    --allowedTools "Bash(git commit:*)" "Bash(pytest:*)" "Bash(python -m pytest:*)" "Bash(.venv/bin/python -m pytest:*)" "Bash(.venv/bin/pytest:*)"
  # The tests named in the task are ones that do not replay recordings: before step 4 records again, the
  # reader tests fail here only because the recordings are older than the prompt (part D allows that),
  # and a failing test run would not count as done.
  # git commit --dry-run fails with "nothing to commit" even with --allow-empty, so the session makes a
  # real empty commit, and it is taken back here whatever the session did.
  local before; before="$(git rev-parse HEAD)"
  if [ "$dry" = 1 ]; then python scripts/fake_claude.py "$@" > "$work/session.jsonl"
  else command -v claude >/dev/null || { echo "claude is not on PATH"; return 1; }; claude "$@" > "$work/session.jsonl"; fi
  local ran=$?
  while [ "$(git rev-parse HEAD)" != "$before" ] && [ "$(git log -1 --format=%s)" = preflight ] &&
        git diff --quiet HEAD~1 HEAD; do git reset -q --soft HEAD~1; done
  [ "$(git rev-parse HEAD)" = "$before" ] || { echo "the session left commits other than the empty preflight one: look at git log"; return 1; }
  [ "$ran" = 0 ] || return 1
  python scripts/session_summary.py "$work/session.jsonl" "$work/session.md" >/dev/null || return 1
  grep -E '^### ' "$work/session.md"
  python scripts/session_summary.py --check "$work/session.md"
}

pf() {
  if [ "$dry" = 1 ]; then echo "dry run: no browser in the cloud"; return 0; fi
  python - <<'PY'
from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    page = browser.new_page()
    page.set_content("<h1>Rulegate</h1>")
    print("Chromium loaded a page:", page.inner_text("h1"))
    browser.close()
PY
}

check A "State of this checkout" pa
check B "One model call" pb
check C "Voice and transcription" pc
check D "Every test on this disk" pd
check E "Headless Claude Code under the hook: DO FIRST, the tests, the commit passing" pe
check F "Headless browser" pf
printf '\n== Preflight%s%s\n' "$([ "$dry" = 1 ] && echo ' (dry run)')" "$results"
[ "$failed" = 0 ] && echo "All parts passed: now run bash scripts/run_on_mac.sh as asked" || echo "Fix the failed parts before the full run."
exit "$failed"
