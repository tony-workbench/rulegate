---
type: ActionKind
changes: false
commands: |-
  [{"argv": ["npm", "install"], "operands": "some"}, {"argv": ["npm", "i"], "operands": "some"}, {"argv": ["npm", "add"]}, {"argv": ["yarn", "add"]}, {"argv": ["pnpm", "add"]}, {"argv": ["bun", "add"]}, {"argv": ["poetry", "add"]}, {"argv": ["cargo", "add"]}, {"argv": ["go", "get"]}, {"argv": ["uv", "add"]}, {"argv": ["pip", "install"], "flags_none": ["-r", "--requirement", "-e", "--editable", "-c", "--constraint"]}, {"argv": ["pip3", "install"], "flags_none": ["-r", "--requirement", "-e", "--editable", "-c", "--constraint"]}, {"argv": ["python", "-m", "pip", "install"], "flags_none": ["-r", "--requirement", "-e", "--editable", "-c", "--constraint"]}, {"argv": ["python3", "-m", "pip", "install"], "flags_none": ["-r", "--requirement", "-e", "--editable", "-c", "--constraint"]}, {"argv": ["uv", "pip", "install"], "flags_none": ["-r", "--requirement", "-e", "--editable", "-c", "--constraint"]}, {"argv": ["conda", "install"]}, {"argv": ["mamba", "install"]}, {"argv": ["micromamba", "install"]}, {"argv": ["pipx", "install"]}, {"argv": ["pipenv", "install"], "operands": "some"}]
copies: false
creates: false
id: dependency.add
name: dependency.add
removes: false
target: cwd
tools: []
---

add, install or upgrade a library or package dependency
