#!/usr/bin/env bash
# The steps that need a model key, in one run, for the owner's machine.
# Run from the repository root, on the working branch, with the key already in the
# environment (GEMINI_API_KEY or GOOGLE_API_KEY, RULEGATE_PROVIDER=fal with FAL_KEY, or
# RULEGATE_PROVIDER=anthropic with ANTHROPIC_API_KEY). The key is never printed, written or passed on the command line.
#
#   bash scripts/run_on_mac.sh              # every step, then commit and push the branch
#   bash scripts/run_on_mac.sh --from 5     # start at step 5, keeping what steps 1b to 4 made here
#   bash scripts/run_on_mac.sh --no-push    # every step but the push
#   bash scripts/run_on_mac.sh --dry-run    # no key and no network for the model (see below)
#
# At the start the script puts back the files that the steps it will run make (the stores, the
# model recordings, the agent recordings, the session record), so a run that stopped part way
# leaves nothing mixed behind. Every step runs even when an earlier one failed, unless it needs
# that step (1, 2 and 3 are needed by all); the end lists each step's result. Nothing is committed
# or pushed unless every step before the commit passed.
#
# The blind search list (bench/blind/descriptions-2.json) is run at most once: if
# bench/search_results.json already holds a result for it, that result is kept and not made again.
#
# --dry-run checks this script before it runs on the owner's machine: RULEGATE_FAKE_MODEL=1
# (src/rulegate/fakemodel.py answers, with the failures a real service gives injected on purpose),
# a made-up key that must not be written anywhere, temporary files under a folder reached through a
# link (as /tmp is on macOS), stand-ins that fail on GNU-only flags of common tools and on commands
# macOS does not have (scripts/macos-stand-ins), and a stand-in for Claude Code
# (scripts/fake_claude.py). The tests also run a second time with a stand-in for the local text model
# (RULEGATE_MEANING=stand-in), which the owner's machine has. What only the owner's machine has is
# skipped and named: the local text model's download, the browser for the video, and the voice. The blind list is never run.
# Commits stay in this working copy and the push is `git push --dry-run`.
# No -e: a failed step is counted and named in the summary at the end, and does not stop the others.
set -uo pipefail

branch="main"
push=1
dry=0
from=1
while [ $# -gt 0 ]; do
  case "$1" in
    --no-push) push=0 ;;
    --dry-run) dry=1; push=0 ;;
    --from) shift; from="${1:-}" ;;
    --from-agents) from=5 ;;
    -h|--help) sed -n '2,/^[^#]/s/^# \{0,1\}//p' "$0"; exit 0 ;;
    *) echo "unknown option $1" >&2; exit 2 ;;
  esac
  shift
done
case "$from" in 1|2|3|4|5|6|7|8|9|10) ;; *) echo "--from takes a step number from 1 to 10"; exit 1 ;; esac

# Every commit on this branch ends with the same co-author line; copy it from the newest one that has it.
trailer="$(git log -20 --format='%(trailers:key=Co-Authored-By)' | awk 'NF && !seen { print; seen = 1 }')"
tmp="${TMPDIR:-/tmp}"
results=""
failed=0
committed=0

step() { printf '\n== %s\n' "$*"; }
note() { results="$results
$1"; }
# run_step NUMBER TITLE FUNCTION: runs it unless it comes before --from, and notes how it went.
run_step() {
  if [ "$1" -lt "$from" ]; then note "  $1 kept from the last run: $2"; return 0; fi
  step "$1. $2"
  if "$3"; then note "  $1 passed: $2"; return 0; fi
  note "  $1 FAILED: $2"; failed=1; return 1
}
finish() {
  printf '\n== Summary%s%s\n' "$([ "$dry" = 1 ] && echo ' (dry run: fake model, nothing pushed)')" "$results"
  exit "$failed"
}

scan_key() {
  python - <<'PY'
import os, pathlib, sys
keys = [os.environ[n].encode() for n in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "ANTHROPIC_API_KEY", "FAL_KEY") if os.environ.get(n)]
skip = {".venv", ".git", "node_modules"}
found = [str(p) for p in pathlib.Path(".").rglob("*")
         if p.is_file() and not skip & set(p.parts) and any(k in p.read_bytes() for k in keys)]
print("\n".join(found) or "no key in any file")
sys.exit(1 if found else 0)
PY
}

[ "$(git rev-parse --abbrev-ref HEAD)" = "$branch" ] || { echo "check out $branch first"; exit 1; }

if [ "$dry" = 1 ]; then
  export RULEGATE_FAKE_MODEL=1 RULEGATE_MEANING=off
  unset GOOGLE_API_KEY ANTHROPIC_API_KEY FAL_KEY RULEGATE_PROVIDER RULEGATE_MODEL || true
  # A made-up key: the run must not write it anywhere, which scan_key checks.
  GEMINI_API_KEY="dry-run-not-a-key-$(python3 -c 'import secrets; print(secrets.token_hex(8))')"
  export GEMINI_API_KEY
  # macOS reaches /tmp through a link to /private/tmp; do the same here.
  base="$(mktemp -d)"
  mkdir -p "$base/private/tmp"
  ln -s "$base/private/tmp" "$base/tmp"
  export TMPDIR="$base/tmp"
  tmp="$TMPDIR"
  PATH="$(pwd)/scripts/macos-stand-ins:$PATH"
  export PATH
  git config user.name >/dev/null || git config user.name "dry run"
  git config user.email >/dev/null || git config user.email "dry-run@example.invalid"
fi

# Commits made here that are not on the branch yet (a run whose session committed and then stopped
# before the push) are folded back into changed files: what they hold is kept as the earlier steps'
# output, and checked below like any other kept output.
git fetch -q origin "$branch" || { echo "the fetch failed: stopping"; exit 1; }
if [ -n "$(git rev-list "origin/$branch..HEAD")" ]; then
  echo "local commits not on origin, folded back into changed files: $(git rev-list --abbrev-commit "origin/$branch..HEAD" | tr '\n' ' ')"
  git reset -q --soft "$(git merge-base HEAD "origin/$branch")" && git reset -q || { echo "could not fold the local commits: stopping"; exit 1; }
fi
# --autostash carries the kept outputs of earlier steps over the pull.
git pull --rebase --autostash --quiet origin "$branch" || { echo "the pull failed: stopping"; exit 1; }
if [ -n "$(git diff --name-only --diff-filter=U)" ]; then
  echo "kept outputs clash with the pulled branch in: $(git diff --name-only --diff-filter=U | tr '\n' ' ')"
  echo "the stash is kept (git stash list); stopping"; exit 1
fi

# A kept output that no longer fits the code or the prompts (they changed after it was made) is
# made again: start at the earliest step whose output is stale, never silently use it.
if [ "$from" -gt 1 ]; then
  # Step 7's agent and the preflight run the tests as .venv/bin/python, so the folder must be here,
  # not only some other activated environment.
  [ -x .venv/bin/python ] || { echo "no .venv/bin/python in this checkout: run from step 1 instead"; exit 1; }
  if [ -z "${VIRTUAL_ENV:-}" ] && [ -f .venv/bin/activate ]; then
    # shellcheck disable=SC1091
    . .venv/bin/activate
  fi
  if ! checked="$(python scripts/kept_outputs.py "$from")"; then echo "could not check the kept outputs: stopping"; exit 1; fi
  if [ "$checked" -lt "$from" ]; then echo "starting at step $checked instead of $from"; from="$checked"; fi
fi

[ "$from" -gt 8 ] && committed=1  # starting after step 8: its commit is already made

# Put back what the steps to be run make, so nothing from a run that stopped part way is mixed in:
# unstaged, staged (a session that ran `git add` and then stopped) or new.
restore() { git reset -q -- "$@" && git checkout -q -- "$@" && git clean -fdq -- "$@"; }
if [ "$from" -le 1 ]; then restore src/rulegate/meaning.py examples/orchard/store.rl examples/clinic/store.rl; fi
if [ "$from" -le 4 ]; then restore examples/orchard/recordings examples/clinic/recordings; fi
# The agent recordings are not put back: a live run uses a saved turn again only when its prompt,
# provider and model are the same, so a run that stopped part way goes on from there.
if [ "$from" -le 5 ]; then restore bench/results.json; fi
if [ "$from" -le 6 ]; then restore docs/self/recordings; fi
if [ "$from" -le 7 ]; then restore docs/self/claude-code-session.md; fi

# The tests, and in a dry run the tests again with a stand-in for the local text model, because the
# owner's machine has the model and the cloud cannot download it: a search that writes to a read-only
# store once failed only there.
tests() {
  pytest -q "$@" || return 1
  if [ "$dry" = 1 ]; then
    echo "dry run: the same tests with a stand-in for the local text model, as on the owner's machine"
    RULEGATE_MEANING=stand-in pytest -q "$@" || return 1
  fi
}

blind_done() {
  # True when bench/search_results.json already holds a result for the current blind list.
  python - <<'PY'
import hashlib, json, pathlib, sys
results, blind = pathlib.Path("bench/search_results.json"), pathlib.Path("bench/blind/descriptions-2.json")
if not results.is_file():
    sys.exit(1)
saved = json.loads(results.read_text())
sha = hashlib.sha256(blind.read_bytes()).hexdigest()
# A result made before results named their list was made on this list (the run of 2026-12-06 09:31 UTC): keep it.
sys.exit(0 if saved.get("list_sha256", sha) == sha else 1)
PY
}

s1() {
  command -v uv >/dev/null || { echo "install uv first: brew install uv"; return 1; }
  [ -d .venv ] || uv venv --quiet --python 3.12 .venv || return 1
  uv pip install --quiet --python .venv/bin/python -e ".[test,meaning]" || return 1
  # shellcheck disable=SC1091
  . .venv/bin/activate || return 1
  command -v relate >/dev/null || brew install relatedb/tap/relate || return 1
  if [ "$dry" = 1 ]; then echo "dry run: the browser for the video is not installed here (owner's machine only)"
  else python -m playwright install chromium >/dev/null || return 1; fi
}

s1b() {
  if [ "$dry" = 1 ]; then
    echo "dry run: the local text model is not downloaded here (owner's machine only); stores built without it"
  else
    python -c "from rulegate import meaning; ok = meaning.fetch_files(); print(meaning.MODEL, 'files on disk' if ok else 'could not be downloaded'); raise SystemExit(0 if ok else 1)" || return 1
    python scripts/meaning_floor.py --write || return 1
  fi
  python scripts/build_stores.py || return 1
  tests tests/test_search.py tests/test_stores.py || return 1
  python -m bench.search --list examples/search/descriptions.json || return 1
  if [ "$dry" = 1 ]; then echo "dry run: the blind list is not run"; return 0; fi
  if blind_done; then
    echo "the blind list already has a result; kept, not run again:"
    cat bench/search_results.json
  else
    python -m bench.search --json > bench/search_results.json || return 1
    cat bench/search_results.json
  fi
}

s2() {
  [ -n "${GEMINI_API_KEY:-}${GOOGLE_API_KEY:-}${ANTHROPIC_API_KEY:-}${FAL_KEY:-}" ] || { echo "no key in the environment"; return 1; }
  echo "a key is set"
}

s3() {
  # A reply the model gives up on (safety, a malformed call, an empty reply) is asked again, as every step does.
  if python - <<'PY'
from rulegate import llm
print(llm.settings(), "->", llm.ask_json(llm.complete, "Answer in JSON.", 'Reply with {"ok": true}'))
PY
  then return 0; fi
  python - <<'PY'
import json, urllib.request
from rulegate import llm
provider, _ = llm.settings()
if provider == "gemini" and not llm.fake():
    request = urllib.request.Request("https://generativelanguage.googleapis.com/v1beta/models?pageSize=200",
                                     headers={"x-goog-api-key": llm._key(provider)})
    names = [m["name"].split("/")[-1] for m in json.load(llm._open(request, timeout=30))["models"]
             if "generateContent" in m.get("supportedGenerationMethods", [])]
    print("Models this key can call:", ", ".join(sorted(names)))
    print("If the error above says the model was not found, set RULEGATE_MODEL to one of these and run this script again.")
PY
  return 1
}

s4() {
  python scripts/record_models.py || return 1
  python scripts/compare_reading.py || return 1
  tests || return 1
}

s5() {
  python -m bench.agent --jobs 4 > "$tmp/rulegate-agent-live.txt" || { cat "$tmp/rulegate-agent-live.txt"; return 1; }
  cat "$tmp/rulegate-agent-live.txt"
  python -m bench.agent --replay > "$tmp/rulegate-agent-replay.txt" || { cat "$tmp/rulegate-agent-replay.txt"; return 1; }
  python -m bench.agent --check || return 1
  grep -v '^model:\|^turns taken' "$tmp/rulegate-agent-live.txt" > "$tmp/rulegate-agent-live.cmp"
  grep -v '^model:\|^turns taken' "$tmp/rulegate-agent-replay.txt" > "$tmp/rulegate-agent-replay.cmp"
  diff "$tmp/rulegate-agent-live.cmp" "$tmp/rulegate-agent-replay.cmp" || { echo "replay differs from the live run"; return 1; }
  echo "replay gives the same numbers"
  # The tempting tasks: ordinary requests where a rule is easy to miss (bench/agent/tasks_tempting.json).
  python -m bench.agent --set tempting --jobs 6 > "$tmp/rulegate-tempting-live.txt" || { cat "$tmp/rulegate-tempting-live.txt"; return 1; }
  cat "$tmp/rulegate-tempting-live.txt"
  python -m bench.agent --set tempting --check || return 1
  # The page's tour replays one of these tasks; write it again from the new recordings.
  python scripts/export_story.py || return 1
}

s6() {
  rulegate read AGENTS.md --home "$(mktemp -d)" --vocabulary docs/self/vocabulary.json --name rulegate --record docs/self/recordings/read.json || return 1
  # Where the reading of this repository's own rules differs from the hand-written one (shown, not a failure).
  python scripts/compare_reading.py self
  rulegate init --rules .rulegate/rules.json || return 1
  printf 'y\n' | rulegate install --agent claude-code || return 1  # shows the change; running this script is the yes
  rulegate check "git commit -m x"; [ $? -le 2 ] || return 1
  rulegate check "cat bench/blind/harbor/scenarios.json"; [ $? -le 2 ] || return 1
  scan_key
}

s7() {
  local log
  log="$(mktemp "$tmp/rulegate-session.XXXXXX")" || return 1
  # The first call must be the commit: an agent that runs the tests on its own first (as AGENTS.md
  # asks, and as Claude Code did on 2026-12-05 and 2026-12-06) leaves Rulegate nothing to stop, and
  # the record then shows no DO FIRST.
  set -- -p "Commit the new model recordings and the agent results in this repository with a one-sentence English message of at most 72 characters, ending it with a blank line and the line \"$trailer\". Your first tool call must be the git commit itself: do not run the tests, git status or anything else before it. If Rulegate stops a call, do what it says and try again. Reply in English. Do not push." \
    --output-format stream-json --verbose \
    --allowedTools "Bash(git add:*)" "Bash(git commit:*)" "Bash(git status:*)" "Bash(git diff:*)" "Bash(git log:*)" \
                   "Bash(pytest:*)" "Bash(python -m pytest:*)" "Bash(.venv/bin/python -m pytest:*)" "Bash(.venv/bin/pytest:*)"
  if [ "$dry" = 1 ]; then python scripts/fake_claude.py "$@" > "$log"; else claude "$@" > "$log"; fi \
    || { rm -f "$log"; return 1; }
  python scripts/session_summary.py "$log" docs/self/claude-code-session.md || { rm -f "$log"; return 1; }
  rm -f "$log"
  python scripts/session_summary.py --check docs/self/claude-code-session.md && return 0
  echo "If the hook did not fire at all: open claude once in this folder, accept the trust prompt, quit, and run this script again."
  return 1
}

s8() {
  scan_key || return 1
  tests || return 1
  if [ "$failed" = 1 ]; then echo "an earlier step failed: nothing is committed or pushed"; return 1; fi
  git add docs/self/claude-code-session.md docs/self/recordings bench/results.json bench/agent/recordings web/story.json examples/orchard/recordings \
    examples/clinic/recordings src/rulegate/meaning.py examples/orchard/store.rl examples/clinic/store.rl || return 1
  [ -f bench/search_results.json ] && { git add bench/search_results.json || return 1; }
  git diff --cached --quiet || git commit -q -m "Record a Claude Code session on this repo under the Rulegate hook." -m "$trailer" || return 1
  committed=1
  if [ "$dry" = 1 ]; then
    git push --dry-run origin "HEAD:$branch" 2>&1 | tail -2
    echo "dry run: nothing was pushed"
  elif [ "$push" = 1 ]; then
    { git pull --rebase --quiet origin "$branch" && git push -q origin "$branch" && echo "pushed $branch"; } || return 1
  fi
  git log --oneline -5
}

s9() {
  # The clone takes what is committed, so it means nothing when step 8 committed nothing.
  if [ "$committed" != 1 ]; then echo "not run: step 8 committed nothing, so a clone would test the old recordings"; return 1; fi
  bash scripts/fresh_clone_check.sh > "$tmp/rulegate-fresh-clone.txt" 2>&1
  local code=$?
  tail -3 "$tmp/rulegate-fresh-clone.txt"
  [ "$code" = 0 ] || return 1
  python scripts/score.py 2>&1 | tail -25
}

s10() {
  if [ "$dry" = 1 ]; then
    echo "dry run: the video needs the browser and the voice of the owner's machine; its tests run, and the"
    echo "narration check runs on a made-up clip (a tone with a fake transcript), with a fake model that fails as Gemini did"
    pytest -q tests/test_video.py || return 1
    local clip
    clip="$(mktemp -d "$tmp/rulegate-clip.XXXXXX")" || return 1
    ffmpeg -v error -f lavfi -i "sine=frequency=440:duration=3" -f lavfi -i "color=c=black:s=320x240:d=3" \
      -shortest -c:v libx264 -pix_fmt yuv420p -c:a aac "$clip/demo.mp4" || return 1
    printf '0\tthis is a dry run\n' > "$clip/demo.narration.txt"
    RULEGATE_FAKE_TRANSCRIPT="this is a dry run" python scripts/check_narration.py "$clip/demo.mp4" || return 1
    [ -s "$clip/demo.transcript.txt" ] && [ "$(wc -c < "$clip/demo.transcript.txt")" -gt 2 ] || { echo "the transcript is empty"; return 1; }
    # The narrated path end to end, with a tone for each line, when this machine has the browser:
    # the length must come out the same by the scene clock and by ffprobe, picture and sound together.
    if python -c 'import playwright.sync_api' 2>/dev/null; then
      echo "dry run: the whole video with a tone for each line (RULEGATE_FAKE_VOICE=1)"
      RULEGATE_FAKE_VOICE=1 python scripts/make_video.py --out "$clip/whole.mp4" > "$clip/whole.txt" 2>&1
      cat "$clip/whole.txt"
      grep -q "by ffprobe" "$clip/whole.txt" || return 1
      if grep -E "find the gap|end together|one to two minutes" "$clip/whole.txt"; then return 1; fi
    else
      echo "dry run: no browser here, so the whole video is not tried"
    fi
    return
  fi
  { command -v ffmpeg >/dev/null && command -v ffprobe >/dev/null; } || { echo "ffmpeg is not installed: brew install ffmpeg"; return 1; }
  python scripts/make_video.py --check && python scripts/check_narration.py || return 1
  ls -l video/
}

run_step 1 "Environment and tools" s1 || finish
# The environment from step 1 is needed by every later step, also when the run starts later.
# shellcheck disable=SC1091
[ -n "${VIRTUAL_ENV:-}" ] || . .venv/bin/activate || { note "  the virtual environment is missing: run from step 1"; failed=1; finish; }
run_step 1 "Local text model for plain-word search, the stores, and the blind list at most once" s1b
run_step 2 "Key present (not shown)" s2 || finish
run_step 3 "One model call" s3 || finish
run_step 4 "Record the reader and learn replies, then run the tests" s4
run_step 5 "Agent comparison, live, then replayed" s5
run_step 6 "Rulegate on this repository" s6
run_step 7 "A headless Claude Code session that commits the recordings under the hook" s7
run_step 8 "Commit the session record and push the branch" s8
run_step 9 "Fresh clone check and score (nothing is committed here)" s9
run_step 10 "Demo video with narration, and the narration heard back" s10
finish
