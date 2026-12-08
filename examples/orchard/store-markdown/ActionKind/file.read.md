---
type: ActionKind
changes: false
commands: |-
  [{"argv": ["cat"]}, {"argv": ["less"]}, {"argv": ["head"]}, {"argv": ["tail"]}, {"argv": ["grep"], "targets": "all_but_first"}, {"argv": ["cp"], "targets": "all_but_last"}]
copies: false
creates: false
id: file.read
name: file.read
removes: false
target: args
tools:
  - Read
  - Grep
  - Glob
---

read, open, view or print a file
