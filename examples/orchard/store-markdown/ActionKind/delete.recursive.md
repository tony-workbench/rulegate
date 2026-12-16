---
type: ActionKind
changes: false
commands: |-
  [{"argv": ["rm"], "flags_any": ["-r", "-rf", "-fr", "-R", "--recursive"]}, {"argv": ["git", "rm"], "flags_any": ["-r"], "flags_none": ["--cached", "-n", "--dry-run"]}, {"argv": ["find"], "flags_any": ["-delete"]}, {"argv": ["rsync"], "flags_any": ["--delete", "--del", "--delete-before", "--delete-during", "--delete-delay", "--delete-after", "--delete-excluded"], "targets": "last"}, {"argv": ["rimraf"]}, {"argv": ["del"], "flags_none": ["--dry-run", "-d"]}, {"argv": ["del-cli"], "flags_none": ["--dry-run", "-d"]}, {"argv": ["shx", "rm"], "flags_any": ["-r", "-R", "--recursive"]}]
copies: false
creates: false
id: delete.recursive
name: delete.recursive
removes: false
target: args
tools: []
KIND_OF:
  - "[[ActionKind/delete]]"
---

delete a whole folder and everything in it, wipe a directory tree
