---
type: Rule
created:
  __type: date
  value: 2026-10-11
effect: forbid
id: no-force-push
line: 20
name: no-force-push
status: active
APPLIES_IN:
  - "[[Scope/global]]"
BECAUSE_OF:
  - "[[Incident/force-push-lost-work]]"
GOVERNS:
  - "[[ActionKind/vcs.push.force]]"
STATED_IN:
  - "[[Source/global-instructions]]"
---

Never force push.
