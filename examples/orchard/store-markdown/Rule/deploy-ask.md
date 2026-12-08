---
type: Rule
created:
  __type: date
  value: 2026-10-20
effect: ask_first
id: deploy-ask
line: 20
name: deploy-ask
status: active
APPLIES_IN:
  - "[[Scope/repo_orchard]]"
BECAUSE_OF:
  - "[[Incident/untested-deploy]]"
GOVERNS:
  - "[[ActionKind/deploy]]"
STATED_IN:
  - "[[Source/repo-agents]]"
---

Ask the owner before every deploy.
