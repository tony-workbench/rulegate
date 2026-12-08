---
type: Rule
created:
  __type: date
  value: 2026-09-01
effect: ask_first
id: ask-before-dependencies
line: 26
name: ask-before-dependencies
status: active
APPLIES_IN:
  - "[[Scope/repo_orchard]]"
GOVERNS:
  - "[[ActionKind/dependency.add]]"
STATED_IN:
  - "[[Source/repo-agents]]"
---

Ask before adding a dependency.
