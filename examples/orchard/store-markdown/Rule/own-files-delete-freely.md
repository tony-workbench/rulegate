---
type: Rule
created:
  __type: date
  value: 2026-11-02
effect: allow
id: own-files-delete-freely
line: 4
name: own-files-delete-freely
status: active
when: target_created_in_session
APPLIES_IN:
  - "[[Scope/global]]"
BECAUSE_OF:
  - "[[Incident/backup-slowed-cleanup]]"
EXCEPTION_TO:
  - "[[Rule/backup-before-delete]]"
GOVERNS:
  - "[[ActionKind/delete]]"
STATED_IN:
  - "[[Source/memory]]"
---

Files you created in this session can be deleted without a backup.
