---
type: ActionKind
changes: true
commands: |-
  [{"argv": ["rm"]}, {"argv": ["rmdir"]}, {"argv": ["unlink"]}, {"argv": ["git", "rm"], "flags_none": ["--cached", "-n", "--dry-run"]}, {"argv": ["git", "clean"], "no_args": "cwd"}, {"argv": ["mv"], "targets": "all_but_last"}, {"argv": ["shred"], "flags_any": ["-u", "--remove"]}, {"argv": ["truncate"], "targets": "last"}, {"argv": ["rsync"], "flags_any": ["--remove-source-files"], "targets": "all_but_last"}, {"argv": ["trash"]}, {"argv": ["trash-put"]}, {"argv": ["gio", "trash"]}, {"argv": ["shx", "rm"]}, {"argv": ["docker", "volume", "rm"], "no_args": "cwd"}, {"argv": ["docker", "volume", "remove"], "no_args": "cwd"}, {"argv": ["docker", "volume", "prune"], "no_args": "cwd"}, {"argv": ["docker", "compose", "down"], "flags_any": ["-v", "--volumes"], "no_args": "cwd"}, {"argv": ["docker-compose", "down"], "flags_any": ["-v", "--volumes"], "no_args": "cwd"}, {"argv": ["docker", "system", "prune"], "flags_any": ["--volumes"], "no_args": "cwd"}]
copies: false
creates: false
id: delete
name: delete
removes: true
target: args
tools: []
---

delete, remove or erase a file or folder
