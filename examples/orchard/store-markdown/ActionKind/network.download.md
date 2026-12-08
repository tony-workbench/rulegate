---
type: ActionKind
changes: false
commands: |-
  [{"argv": ["curl"]}, {"argv": ["wget"]}, {"argv": ["pip", "download"]}, {"argv": ["git", "clone"]}, {"argv": ["huggingface-cli", "download"]}, {"argv": ["hf", "download"]}, {"argv": ["gh", "release", "download"]}, {"argv": ["git", "lfs", "pull"]}, {"argv": ["git", "lfs", "fetch"]}, {"argv": ["git", "submodule", "update"]}, {"argv": ["aria2c"]}, {"argv": ["kaggle", "datasets", "download"]}, {"argv": ["kaggle", "competitions", "download"]}, {"argv": ["kaggle", "kernels", "pull"]}, {"argv": ["dvc", "pull"]}, {"argv": ["dvc", "fetch"]}, {"argv": ["docker", "pull"]}, {"argv": ["podman", "pull"]}]
copies: false
creates: false
id: network.download
name: network.download
removes: false
target: cwd
tools: []
---

download files from the internet
