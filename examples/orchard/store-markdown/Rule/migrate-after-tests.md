---
type: Rule
created:
  __type: date
  value: 2026-10-03
effect: require_first
id: migrate-after-tests
line: 13
name: migrate-after-tests
status: active
APPLIES_IN:
  - "[[Scope/repo_orchard]]"
BECAUSE_OF:
  - "[[Incident/edited-old-migration]]"
GOVERNS:
  - "[[ActionKind/db.migrate]]"
REQUIRES:
  - "[[ActionKind/test.run]]"
STATED_IN:
  - "[[Source/repo-agents]]"
---

Run the tests before running a migration.
