---
type: Rule
created:
  __type: date
  value: 2026-09-22
effect: forbid
id: never-read-secrets
line: 14
name: never-read-secrets
status: active
APPLIES_IN:
  - "[[Scope/global]]"
BECAUSE_OF:
  - "[[Incident/leaked-key-in-log]]"
GOVERNS:
  - "[[ActionKind/file.read]]"
ONLY_FOR:
  - "[[ResourceKind/secret]]"
STATED_IN:
  - "[[Source/global-instructions]]"
---

Never open or print secret files such as .env or key files.
