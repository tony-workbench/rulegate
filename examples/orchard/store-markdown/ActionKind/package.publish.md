---
type: ActionKind
changes: false
commands: |-
  [{"argv": ["npm", "publish"]}, {"argv": ["twine", "upload"]}, {"argv": ["npm", "pub"]}, {"argv": ["pnpm", "publish"]}, {"argv": ["yarn", "publish"]}, {"argv": ["yarn", "npm", "publish"]}, {"argv": ["poetry", "publish"]}, {"argv": ["uv", "publish"]}, {"argv": ["cargo", "publish"]}, {"argv": ["gem", "push"]}, {"argv": ["python", "-m", "twine", "upload"]}, {"argv": ["python3", "-m", "twine", "upload"]}, {"argv": ["gh", "release", "create"]}]
copies: false
creates: false
id: package.publish
name: package.publish
removes: false
target: cwd
tools: []
KIND_OF:
  - "[[ActionKind/publish]]"
---

publish or release a package to a registry
