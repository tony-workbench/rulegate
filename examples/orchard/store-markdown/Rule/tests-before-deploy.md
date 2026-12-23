---
type: Rule
created:
  __type: date
  value: 2026-10-20
effect: require_first
id: tests-before-deploy
line: 19
name: tests-before-deploy
status: active
APPLIES_IN:
  - "[[Scope/repo_orchard]]"
BECAUSE_OF:
  - "[[Incident/untested-deploy]]"
GOVERNS:
  - "[[ActionKind/deploy]]"
REQUIRES:
  - "[[ActionKind/test.run]]"
STATED_IN:
  - "[[Source/repo-agents]]"
---

Run the tests before a deploy.
