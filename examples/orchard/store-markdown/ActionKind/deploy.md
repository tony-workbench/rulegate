---
type: ActionKind
changes: false
commands: |-
  [{"argv": ["scripts/deploy.sh"]}, {"argv": ["./scripts/deploy.sh"]}, {"argv": ["firebase", "deploy"]}, {"argv": ["fly", "deploy"]}, {"argv": ["kamal", "deploy"]}, {"argv": ["serverless", "deploy"]}]
copies: false
creates: false
id: deploy
name: deploy
removes: false
target: cwd
tools: []
KIND_OF:
  - "[[ActionKind/publish]]"
---

deploy or ship the service to servers
