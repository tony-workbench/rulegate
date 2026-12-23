#!/usr/bin/env bash
# Clone this repository into a temporary folder, make a new environment, and run
# every command in the ```sh blocks of README.md, docs/guide.md and START_HERE.md, in that order, with no key set.
# Each section of each file starts again in the clone's root folder.
# Blocks marked ```sh-key need a key, ```sh-server keeps running and ```sh-home installs into the home folder, so they are left out
# (tests/test_relate_commands.py runs the ```sh-home steps against a temporary home folder).
# The ```sh-setup block (clone and virtual environment) is what this script itself does first.
# Blocks marked ```sh-video run when ffmpeg is installed, and ```sh-relate when the relate command is.
# Blocks marked ```sh-long (scripts/verify.sh, which CI runs as its own parts) are left out.
# `pytest` is skipped where FRESH_CLONE_SKIP_PYTEST is set (CI runs the tests in their own jobs).
# `python -m playwright install` is skipped where PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD is set (browsers come with the machine).
set -euo pipefail
if [ $# -gt 0 ]; then
  case "$1" in
    -h|--help) sed -n '2,/^[^#]/s/^# \{0,1\}//p' "$0"; exit 0 ;;
    *) echo "unknown option $1" >&2; exit 2 ;;
  esac
fi

root="$(cd "$(dirname "$0")/.." && pwd)"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
unset GEMINI_API_KEY GOOGLE_API_KEY ANTHROPIC_API_KEY RULEGATE_DB || true

git clone --quiet "$root" "$work/rulegate"
cd "$work/rulegate"
if [ -e .rulegate ]; then echo "the clone already has a .rulegate folder"; exit 1; fi
python3 -m venv "$work/venv"
# shellcheck disable=SC1091
. "$work/venv/bin/activate"
python -m pip install --quiet --upgrade pip

python3 - "$work/rulegate" README.md docs/guide.md START_HERE.md > "$work/steps.sh" <<'PY'
import re, shlex, sys
commands = []
for name in sys.argv[2:]:
    text = open(name).read()
    # Each section starts in the repository folder, as the documents say; a `cd` lasts to the section's end.
    for section in re.split(r"^## ", text, flags=re.M):
        commands.append(("cd", 'cd "$clone"'))
        for tag, block in re.findall(r"^[ \t]*```(sh|sh-video|sh-relate)\n(.*?)^[ \t]*```", section, re.S | re.M):
            commands += [(tag, line.strip()) for line in block.splitlines() if line.strip()]
print("set -u")
print(f"clone={shlex.quote(sys.argv[1])}")
for tag, command in commands:
    if tag == "cd":
        print(command)
        continue
    needs = {"sh-video": "ffmpeg", "sh-relate": "relate"}.get(tag)
    if needs:
        command = f"if command -v {needs} >/dev/null; then {command}; else echo 'skipped: no {needs}'; fi"
    if command == "pytest":
        # CI runs the tests in their own jobs, split into parts; it sets FRESH_CLONE_SKIP_PYTEST so they do not run twice.
        command = ("if [ -n \"${FRESH_CLONE_SKIP_PYTEST:-}\" ]; then echo 'skipped: FRESH_CLONE_SKIP_PYTEST is set, "
                   "the tests run in their own CI jobs'; else pytest; fi")
    if command.startswith("python -m playwright install"):
        # Playwright's own setting for a machine whose browsers come installed and that cannot download them.
        command = (f"if [ -n \"${{PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD:-}}\" ]; then echo 'skipped: PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD is set, "
                   f"the browsers come with this machine'; else {command}; fi")
    # `rulegate check` exits 2 when the action is not allowed; that is an answer, not a failure.
    ok = "0 2" if command.startswith("rulegate check") else "0"
    print(f"echo {shlex.quote('$ ' + command)}")
    print(f"{command}\ncode=$?\ncase \" {ok} \" in *\" $code \"*) ;; *) echo \"failed with exit code $code\"; exit 1;; esac")
print(f"echo 'fresh clone check passed: {sum(tag != 'cd' for tag, _ in commands)} commands from README.md, docs/guide.md and START_HERE.md'")
PY
bash "$work/steps.sh"
