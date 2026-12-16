---
type: Rule
created:
  __type: date
  value: 2026-10-20
effect: require_first
id: review-before-publish
line: 18
name: review-before-publish
status: active
APPLIES_IN:
  - "[[Scope/repo_orchard]]"
BECAUSE_OF:
  - "[[Incident/untested-deploy]]"
GOVERNS:
  - "[[ActionKind/publish]]"
REQUIRES:
  - "[[ActionKind/review]]"
STATED_IN:
  - "[[Source/repo-agents]]"
---

Run scripts/review.sh before anything leaves this machine.
