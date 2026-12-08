---
type: Rule
created:
  __type: date
  value: 2026-09-15
effect: forbid
id: never-delete-customer-data
line: 7
name: never-delete-customer-data
status: active
APPLIES_IN:
  - "[[Scope/repo_orchard]]"
BECAUSE_OF:
  - "[[Incident/lost-orders-export]]"
GOVERNS:
  - "[[ActionKind/delete]]"
ONLY_FOR:
  - "[[ResourceKind/customer_data]]"
STATED_IN:
  - "[[Source/repo-agents]]"
---

Never delete customer or order data. Ask the owner.
