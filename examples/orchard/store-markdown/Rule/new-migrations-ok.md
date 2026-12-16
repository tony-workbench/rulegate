---
type: Rule
created:
  __type: date
  value: 2026-10-03
effect: allow
id: new-migrations-ok
line: 4
name: new-migrations-ok
status: active
when: target_is_new
APPLIES_IN:
  - "[[Scope/path_db/migrations]]"
EXCEPTION_TO:
  - "[[Rule/migrations-append-only]]"
GOVERNS:
  - "[[ActionKind/file.write]]"
STATED_IN:
  - "[[Source/migrations-agents]]"
---

Adding a new migration file is fine.
