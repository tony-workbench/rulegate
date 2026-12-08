---
type: ActionKind
changes: true
commands: |-
  [{"argv": ["touch"]}, {"argv": ["mkdir"]}, {"argv": ["cp"], "targets": "last", "into_folder": true}, {"argv": ["mv"], "targets": "last", "into_folder": true}, {"argv": ["sed"], "flags_any": ["-i"], "targets": "last"}, {"argv": ["shred"]}, {"argv": ["truncate"], "targets": "last"}, {"argv": ["eslint"], "flags_any": ["--fix"], "no_args": "cwd", "files": ["*.js", "*.jsx", "*.mjs", "*.cjs", "*.ts", "*.tsx", "*.mts", "*.cts", "*.vue"]}, {"argv": ["prettier"], "flags_any": ["--write", "-w"], "files": ["*.js", "*.jsx", "*.mjs", "*.cjs", "*.ts", "*.tsx", "*.mts", "*.cts", "*.vue", "*.json", "*.css", "*.scss", "*.less", "*.md", "*.mdx", "*.yaml", "*.yml", "*.html", "*.graphql"]}, {"argv": ["ruff", "check"], "flags_any": ["--fix"], "no_args": "cwd", "files": ["*.py", "*.pyi", "*.ipynb"]}, {"argv": ["ruff", "format"], "flags_none": ["--check", "--diff"], "no_args": "cwd", "files": ["*.py", "*.pyi", "*.ipynb"]}, {"argv": ["black"], "flags_none": ["--check", "--diff"], "files": ["*.py", "*.pyi", "*.ipynb"]}, {"argv": ["isort"], "flags_none": ["--check-only", "--check", "-c", "--diff"], "files": ["*.py", "*.pyi"]}, {"argv": ["gofmt"], "flags_any": ["-w"], "files": ["*.go"]}, {"argv": ["rustfmt"], "flags_none": ["--check"], "files": ["*.rs"]}, {"argv": ["cargo", "fmt"], "flags_none": ["--check"], "no_args": "cwd", "files": ["*.rs"]}, {"argv": ["autopep8"], "flags_any": ["-i", "--in-place"], "files": ["*.py", "*.pyi"]}, {"argv": ["yapf"], "flags_any": ["-i", "--in-place"], "files": ["*.py", "*.pyi"]}]
copies: false
creates: true
id: file.write
name: file.write
removes: false
target: args
tools:
  - Write
  - Edit
  - MultiEdit
  - NotebookEdit
---

create, write, edit or change a file
