---
type: ActionKind
changes: false
commands: |-
  [{"argv": ["git", "rebase"]}, {"argv": ["git", "reset"], "flags_any": ["--hard", "--soft", "--mixed", "--merge", "--keep"]}, {"argv": ["git", "commit"], "flags_any": ["--amend"]}, {"argv": ["git", "filter-branch"]}, {"argv": ["git", "filter-repo"]}, {"argv": ["git", "branch"], "flags_any": ["-f", "--force"]}, {"argv": ["git", "update-ref"]}, {"argv": ["git", "pull"], "flags_any": ["--rebase", "-r"]}, {"argv": ["git", "checkout"], "flags_any": ["-B"]}, {"argv": ["git", "switch"], "flags_any": ["-C", "--force-create"]}]
copies: false
creates: false
id: vcs.history.rewrite
name: vcs.history.rewrite
removes: false
target: cwd
tools: []
---

rewrite git history: rebase, reset, amend or squash commits
