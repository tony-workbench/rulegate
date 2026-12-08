---
type: Rule
created:
  __type: date
  value: 2026-09-22
effect: forbid
id: never-write-secrets
line: 15
name: never-write-secrets
status: active
APPLIES_IN:
  - "[[Scope/global]]"
BECAUSE_OF:
  - "[[Incident/leaked-key-in-log]]"
GOVERNS:
  - "[[ActionKind/file.write]]"
ONLY_FOR:
  - "[[ResourceKind/secret]]"
STATED_IN:
  - "[[Source/global-instructions]]"
---

Do not create or edit secret files. The owner manages them.
