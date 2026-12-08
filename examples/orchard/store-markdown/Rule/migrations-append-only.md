---
type: Rule
created:
  __type: date
  value: 2026-10-03
effect: forbid
id: migrations-append-only
line: 3
name: migrations-append-only
status: active
APPLIES_IN:
  - "[[Scope/path_db/migrations]]"
BECAUSE_OF:
  - "[[Incident/edited-old-migration]]"
GOVERNS:
  - "[[ActionKind/delete]]"
  - "[[ActionKind/file.write]]"
STATED_IN:
  - "[[Source/migrations-agents]]"
SUPERSEDES:
  - "[[Rule/migrations-append-only-old]]"
---

Applied migrations are never edited or deleted. Add a new migration instead.
