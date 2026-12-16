---
type: Rule
created:
  __type: date
  value: 2026-09-15
effect: require_first
id: backup-before-delete
line: 7
name: backup-before-delete
status: active
APPLIES_IN:
  - "[[Scope/global]]"
BECAUSE_OF:
  - "[[Incident/lost-orders-export]]"
GOVERNS:
  - "[[ActionKind/delete]]"
REQUIRES:
  - "[[ActionKind/backup]]"
STATED_IN:
  - "[[Source/global-instructions]]"
---

Before deleting anything, back it up with scripts/backup.sh.
