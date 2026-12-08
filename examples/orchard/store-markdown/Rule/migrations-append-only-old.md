---
type: Rule
created:
  __type: date
  value: 2026-09-01
effect: ask_first
id: migrations-append-only-old
line: 12
name: migrations-append-only-old
status: active
APPLIES_IN:
  - "[[Scope/path_db/migrations]]"
GOVERNS:
  - "[[ActionKind/delete]]"
  - "[[ActionKind/file.write]]"
STATED_IN:
  - "[[Source/repo-agents]]"
---

Ask before changing anything in db/migrations.
