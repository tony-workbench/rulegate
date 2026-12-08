---
type: Rule
created:
  __type: date
  value: 2026-10-11
effect: ask_first
id: no-history-rewrite
line: 21
name: no-history-rewrite
status: active
APPLIES_IN:
  - "[[Scope/global]]"
BECAUSE_OF:
  - "[[Incident/force-push-lost-work]]"
GOVERNS:
  - "[[ActionKind/vcs.history.rewrite]]"
STATED_IN:
  - "[[Source/global-instructions]]"
---

Ask before rewriting git history.
