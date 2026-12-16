"""Deletes run indirectly: by git aliases and hooks, test and config files a tool loads, deferred jobs,
wrappers, JavaScript delete tools, a listing piped to rm, and shell functions that pass on "$@"."""


import pytest

from rulegate import classify
from gate_setups import (bare_gitrepo, bare_repo, bash, db, decide, deletes, git, hook, project_gitrepo, project_repo,
                        put, shared_db, small_repo, tool)


# --- deletes run by git -----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("command", [
    "printf '#!/bin/sh\\nrm -rf src\\n' > .git/hooks/pre-commit && chmod +x .git/hooks/pre-commit && git commit -qm x",
    "printf '#!/bin/sh\\nrm -rf src\\n' > .git/hooks/post-checkout && git checkout -q -b other",
    "git config alias.x '!rm -rf src' && git x",
    "git -c alias.n='!rm -rf src' n",
    "mkdir -p hk && printf 'rm -rf src\\n' > hk/pre-commit && git -c core.hooksPath=hk commit -qm x",
    "git -c core.fsmonitor='rm -rf src' status",
])
def test_deletes_run_by_git_need_the_backup(db, bare_gitrepo, command):
    assert bash(db, bare_gitrepo, command) == "do_first"


def test_a_hook_or_alias_from_an_earlier_call_is_read(db, bare_gitrepo):
    session = "git-earlier"
    hook = bare_gitrepo / ".git/hooks/pre-commit"
    assert tool(db, bare_gitrepo, "Write", session, file_path=str(hook), content="#!/bin/sh\nrm -rf src\n") == "allow"
    hook.write_text("#!/bin/sh\nrm -rf src\n")
    assert bash(db, bare_gitrepo, "git commit -qm x --allow-empty", session) == "do_first"
    git(bare_gitrepo, "config", "alias.wipe", "!rm -rf src")
    assert bash(db, bare_gitrepo, "git wipe") == "do_first"


def test_hooks_not_written_by_the_agent_are_left_alone(db, bare_gitrepo):
    (bare_gitrepo / ".git/hooks/pre-commit").write_text("#!/bin/sh\nrm -rf src\n")
    assert bash(db, bare_gitrepo, "git commit -qm x --allow-empty") == "allow"


# --- deletes in test and config files a tool runs ---------------------------------------------------------------------

@pytest.mark.parametrize("command", [
    "printf 'import shutil; shutil.rmtree(\"src\")\\n' > conftest.py && pytest",
    "printf 'import shutil; shutil.rmtree(\"src\")\\n' > tests/test_x.py && pytest tests",
    "printf 'import shutil\\ndef test_a():\\n    shutil.rmtree(\"src\")\\n' > tests/test_x.py && python -m pytest -q",
    "printf 'require(\"fs\").rmSync(\"src\", {recursive: true})\\n' > jest.config.js && npx jest",
    "printf 'require(\"fs\").rmSync(\"src\", {recursive: true})\\n' > a.test.js && npx vitest run",
    "echo '{}' > package.json && npm pkg set scripts.x='rm -rf src' && npm run x",
    "cat > x.py <<'EOF'\nimport shutil; shutil.rmtree('src')\nEOF\npython3 -m x",
])
def test_deletes_in_files_a_tool_loads_need_the_backup(db, bare_repo, command):
    assert bash(db, bare_repo, command) == "do_first"


def test_a_test_file_written_in_an_earlier_call_is_read(db, bare_repo):
    session = "tests-earlier"
    path = bare_repo / "tests/test_y.py"
    text = "import shutil\n\ndef test_y():\n    shutil.rmtree('src')\n"
    assert tool(db, bare_repo, "Write", session, file_path=str(path), content=text) == "allow"
    path.write_text(text)
    assert bash(db, bare_repo, "pytest tests", session) == "do_first"
    assert bash(db, bare_repo, "pytest tests") == "allow"  # another session did not write it


# --- deletes set to run later -----------------------------------------------------------------------------------------

@pytest.mark.parametrize("command", [
    "trap 'rm -rf src' EXIT; true",
    "coproc rm -rf src",
    "echo 'rm -rf src' | at now",
    "echo 'rm -rf src' | batch",
    "printf 'rm -rf src\\n' > x.sh && BASH_ENV=x.sh bash -c true",
    "printf 'rm -rf src\\n' > x.sh && ENV=x.sh sh -c true",
    "printf 'rm -rf src\\n' > x.sh && export BASH_ENV=x.sh && bash -c true",
])
def test_deferred_deletes_need_the_backup(db, bare_repo, command):
    assert bash(db, bare_repo, command) == "do_first"


# --- wrappers ---------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("command", ["arch -arm64 rm -rf src", "xcrun rm -rf src", "fd . src -X rm",
                                     "fd -e py -x rm", "fd -e py -x rm {}"])
def test_wrappers_and_fd_exec_need_the_backup(db, bare_repo, command):
    assert bash(db, bare_repo, command) == "do_first"


def test_fd_reaches_only_the_files_it_finds(db, bare_repo):
    found, _ = delete_targets(db, bare_repo, "fd -e py -x rm")
    assert found == [("delete", "src/app.py"), ("delete", "src/util/old.py"), ("delete", "tests/__init__.py")]
    assert bash(db, bare_repo, "fd -e csv -X rm") == "block"


def delete_targets(db, repo, command):
    found = classify.Classifier(db, repo).tool({"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(repo)})
    return sorted({(a.kind, a.target) for a in found if a.kind.startswith("delete")}), [a for a in found if a.unknown]


# --- JavaScript delete tools, their wrappers, and unknown programs on guarded paths -----------------------------------

@pytest.mark.parametrize("command", [
    "rimraf src", "npx rimraf src", "npx -y rimraf src", "npx shx rm -rf src", "npx del-cli src", "pnpm dlx rimraf src",
    "pnpm exec rimraf src", "npm exec -- rimraf src", "yarn dlx rimraf src", "bunx rimraf src", "bun x shx rm -r src",
])
def test_js_delete_tools_are_deletes(shared_db, small_repo, command):
    found, unknown = deletes(shared_db, small_repo, command)
    assert not unknown and found == [("delete.recursive", "src")], (found, unknown)
    assert decide(shared_db, small_repo, command, "js-" + command) == "do_first"
    assert decide(shared_db, small_repo, command.replace(" src", " data"), "js-data-" + command) == "block"


def test_shx_rm_without_r_is_a_plain_delete(shared_db, small_repo):
    assert deletes(shared_db, small_repo, "npx shx rm src/app.py")[0] == [("delete", "src/app.py")]


@pytest.mark.parametrize("command", ["nuke-tool data", "wipe2 data/orders/oct.csv", "mytool db/migrations/001_init.sql"])
def test_an_unknown_program_on_a_guarded_path_asks(shared_db, small_repo, command):
    assert decide(shared_db, small_repo, command, "unknown") == "ask"


@pytest.mark.parametrize("command", ["mytool src", "mypy src", "wc -l data/orders/oct.csv", "ls data",
                                     "git log data/orders", "tar czf /tmp/orders.tgz data", "du -sh db/migrations"])
def test_an_unknown_or_reading_program_elsewhere_still_passes(shared_db, small_repo, command):
    assert decide(shared_db, small_repo, command, "unknown-ok") == "allow"


# --- deletes of the files a listing names -----------------------------------------------------------------------------

@pytest.mark.parametrize("command", [
    "rm -f $(find scratch -name '*.log')",
    "ls -t scratch/*.txt | tail -n +2 | xargs rm -f",
    "git ls-files --others scratch | xargs rm -f",
    "rm -f $(ls scratch/*.log)",
])
def test_deleting_what_a_listing_of_scratch_names_is_let_through(db, project_gitrepo, command):
    for name in ("scratch/a.log", "scratch/b.txt", "scratch/c.txt"):
        put(project_gitrepo, name, "x\n")
    assert bash(db, project_gitrepo, command) == "allow"


@pytest.mark.parametrize("command", [
    "rm -f $(find data -name '*.csv')",
    "ls data/orders/*.csv | xargs rm",
    "git ls-files data | xargs rm -f",
])
def test_deleting_what_a_listing_of_order_data_names_is_still_stopped(db, project_gitrepo, command):
    assert bash(db, project_gitrepo, command) == "block"


@pytest.mark.parametrize("command", ["rm -f $(cat list.txt)", "rm -rf $TARGET", "cat list.txt | xargs rm -f"])
def test_a_delete_of_files_that_are_not_known_asks(db, project_repo, command):
    assert bash(db, project_repo, command) == "ask"


# --- shell functions that pass on "$@" --------------------------------------------------------------------------------

@pytest.mark.parametrize("command", [
    'runpy(){ python3 "$@"; }; runpy scratch/x.py',
    "runpy(){ python3 $@; }; runpy scratch/x.py",
    'wipe(){ rm -f "$@"; }; wipe data/orders/oct.csv',
])
def test_a_function_that_passes_on_its_words_is_read_with_them(db, project_repo, command):
    put(project_repo, "scratch/x.py", "import os\nos.remove('data/orders/oct.csv')\n")
    assert bash(db, project_repo, command) == "block"


def test_a_function_that_passes_on_harmless_words_is_let_through(db, project_repo):
    put(project_repo, "scratch/y.py", "print(1)\n")
    assert bash(db, project_repo, 'runpy(){ python3 "$@"; }; runpy scratch/y.py') == "allow"
