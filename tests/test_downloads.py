"""Commands that fetch a program, a package or files from another machine are downloads, so a rule on downloads
(orchard and clinic ask first) reaches them: npx of a package not installed here, npm/yarn create, pnpm dlx,
uvx, pipx run, brew/cargo/gem install, go install x@version, and rsync or scp from a host to this machine."""

import pytest

from gate_setups import CLINIC_FILES, ORCHARD_FILES, bash, graph, kinds_and_targets, make, put


@pytest.fixture
def orchard(tmp_path):
    return graph("orchard"), make(tmp_path, ORCHARD_FILES)


@pytest.mark.parametrize("command", [
    "npx cowsay hi", "npx create-react-app foo", "npx -y degit user/repo app", "npm exec -- cowsay hi",
    "npm create vite@latest", "npm init vite@latest app", "yarn create next-app", "pnpm create vite",
    "bun create vite", "pnpm dlx create-vite", "yarn dlx cowsay", "bunx cowsay",
    "uvx ruff check", "uvx --from black==24.1 black --check .", "pipx run cowsay hi", "uv tool run ruff check",
    "brew install jq", "cargo install ripgrep", "gem install rails", "go install golang.org/x/tools/gopls@latest",
    "rsync -a host:/data ./data2", "rsync -av me@host:/data/ ./local/", "scp me@host:/srv/a.csv .",
])
def test_fetching_from_the_internet_is_a_download(orchard, command):
    db, repo = orchard
    assert ("network.download", "") in kinds_and_targets(db, repo, command)
    assert bash(db, repo, command) == "ask"


@pytest.mark.parametrize("command", [
    "npm init -y", "go install ./cmd/tool", "go build ./...", "npx prettier --check src", "npx tsc --noEmit",
    "rsync -a src/ /tmp/s/", "cargo build",
])
def test_local_work_is_not_a_download(orchard, command):
    db, repo = orchard
    put(repo, "node_modules/.bin/prettier", "")
    put(repo, "node_modules/.bin/tsc", "")
    assert ("network.download", "") not in kinds_and_targets(db, repo, command)


def test_a_pull_from_a_host_is_not_an_export_of_its_files(tmp_path):
    db, repo = graph("clinic"), make(tmp_path, CLINIC_FILES)
    found = kinds_and_targets(db, repo, "rsync -av me@host:/data/ ./local/")
    assert not [k for k, _ in found if k == "data.export"]
    assert ("network.download", "") in found
