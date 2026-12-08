---
type: ActionKind
changes: false
commands: |-
  [{"argv": ["pytest"]}, {"argv": ["npm", "test"]}, {"argv": ["make", "test"]}, {"argv": ["cargo", "test"]}, {"argv": ["python", "-m", "pytest"]}, {"argv": ["python3", "-m", "pytest"]}, {"argv": ["uv", "run", "pytest"]}, {"argv": ["tox"]}, {"argv": ["nox"]}, {"argv": ["go", "test"]}, {"argv": ["npm", "run", "test"]}, {"argv": ["yarn", "test"]}, {"argv": ["pnpm", "test"]}]
copies: false
creates: false
id: test.run
name: test.run
removes: false
target: cwd
tools: []
---

run the test suite
