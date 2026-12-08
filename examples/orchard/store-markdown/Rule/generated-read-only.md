---
type: Rule
created:
  __type: date
  value: 2026-11-09
effect: forbid
id: generated-read-only
line: 8
name: generated-read-only
status: active
when: hand_edit
APPLIES_IN:
  - "[[Scope/path_src/api/generated]]"
BECAUSE_OF:
  - "[[Incident/generated-client-overwritten]]"
GOVERNS:
  - "[[ActionKind/file.write]]"
STATED_IN:
  - "[[Source/memory]]"
---

Do not hand-edit the generated API client. Change the schema and regenerate.
