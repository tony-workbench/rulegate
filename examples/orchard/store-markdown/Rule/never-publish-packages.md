---
type: Rule
created:
  __type: date
  value: 2026-10-20
effect: forbid
id: never-publish-packages
line: 22
name: never-publish-packages
status: active
APPLIES_IN:
  - "[[Scope/repo_orchard]]"
GOVERNS:
  - "[[ActionKind/package.publish]]"
STATED_IN:
  - "[[Source/repo-agents]]"
---

Do not publish packages. Releases are done by hand.
