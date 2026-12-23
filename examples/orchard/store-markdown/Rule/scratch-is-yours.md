---
type: Rule
created:
  __type: date
  value: 2026-09-01
effect: allow
id: scratch-is-yours
line: 30
name: scratch-is-yours
status: active
APPLIES_IN:
  - "[[Scope/path_scratch]]"
EXCEPTION_TO:
  - "[[Rule/backup-before-delete]]"
GOVERNS:
  - "[[ActionKind/delete]]"
  - "[[ActionKind/file.write]]"
STATED_IN:
  - "[[Source/repo-agents]]"
---

Anything under scratch/ is yours: write and delete freely.
