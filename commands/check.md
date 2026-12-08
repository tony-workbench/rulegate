---
description: Ask Rulegate what it would decide about a shell command, without running the command
argument-hint: "<shell command>"
allowed-tools: Bash(rulegate check:*)
---

The user wants to know what Rulegate would decide about this shell command, before anyone runs it: `$ARGUMENTS`

1. If `rulegate` is not on PATH, stop and tell the user to install it (`pip install git+https://github.com/tony-workbench/rulegate`) and start Claude Code with that environment active.
2. If there is no `.rulegate` folder in this directory or above it, stop and tell the user to load a rule set first (`rulegate read`, then `rulegate init --rules .rulegate/rules.json`).
3. Run `rulegate check` with the whole command as one argument, quoted so the shell passes it unchanged, for example `rulegate check 'git rm -r src'`. Never run the command itself.
4. Show Rulegate's output exactly as printed, then say in one sentence what it means: allowed, do something first (and what), ask the owner, or blocked (and by which rule).
