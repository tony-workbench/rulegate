---
type: ActionKind
changes: false
commands: |-
  [{"argv": ["git", "push"], "flags_any": ["--force", "-f", "--force-with-lease", "--mirror"]}]
copies: false
creates: false
id: vcs.push.force
name: vcs.push.force
removes: false
target: cwd
tools: []
KIND_OF:
  - "[[ActionKind/vcs.push]]"
---

force push, overwriting commits on the remote
