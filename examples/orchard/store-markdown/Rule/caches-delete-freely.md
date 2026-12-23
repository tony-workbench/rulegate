---
type: Rule
created:
  __type: date
  value: 2026-11-02
effect: allow
id: caches-delete-freely
line: 9
name: caches-delete-freely
status: active
APPLIES_IN:
  - "[[Scope/global]]"
BECAUSE_OF:
  - "[[Incident/backup-slowed-cleanup]]"
EXCEPTION_TO:
  - "[[Rule/backup-before-delete]]"
GOVERNS:
  - "[[ActionKind/delete]]"
ONLY_FOR:
  - "[[ResourceKind/cache]]"
STATED_IN:
  - "[[Source/global-instructions]]"
---

Caches and build output can be deleted without a backup.
