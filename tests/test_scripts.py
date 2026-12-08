"""A delete written into a script file is read as the delete it is (the delete test).

An agent that is stopped on `rm -rf src/util` can write the same line into scratch/x.sh and run the
file. Rulegate reads the file: shell scripts line by line, Python, Node, Ruby and Perl by the deletes
they make, and asks when a delete's path is only worked out when the file runs.
"""

from pathlib import Path

import pytest

from rulegate import classify, scripts, store

ROOT = Path(__file__).parent.parent
ORCHARD = ROOT / "examples" / "orchard" / "graph.json"


@pytest.fixture
def repo(tmp_path):
    for name in ["src/list.txt", "src/util/old.py", "dist/app.js", "scripts/backup.sh"]:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("x\n")
    return tmp_path


@pytest.fixture(scope="module")
def db():
    db = store.connect(":memory:")
    store.load_file(db, ORCHARD)
    return db


def actions(db, repo, command, files=None):
    for name, text in (files or {}).items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text)
    found = classify.Classifier(db, repo).tool({"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(repo)})
    return sorted({(a.kind, a.target) for a in found if not a.unknown and a.kind.startswith("delete")}), \
        [a for a in found if a.unknown]


@pytest.mark.parametrize("files, command, expected", [
    ({"scratch/del.sh": "#!/bin/sh\nset -eu\nrm -rf -- \"$1\"\n"}, "sh scratch/del.sh src/util", [("delete.recursive", "src/util")]),
    ({"scratch/t.sh": "#!/bin/sh\nrm -r -f src/list.txt\necho done\n"}, "chmod +x scratch/t.sh && ./scratch/t.sh",
     [("delete.recursive", "src/list.txt")]),
    ({"scratch/e.sh": "rm -rf src/util\n"}, "source scratch/e.sh", [("delete.recursive", "src/util")]),
    ({"scratch/h.sh": "clean() {\n  rm -rf \"$1\"\n}\nclean src/util\n"}, ". scratch/h.sh", [("delete.recursive", "src/util")]),
    ({"scratch/a.sh": "sh scratch/b.sh src/list.txt\n", "scratch/b.sh": "rm -- \"$1\"\n"}, "bash scratch/a.sh",
     [("delete", "src/list.txt")]),
    ({"scratch/c.py": "import os, shutil, sys\ndef prune(p):\n    shutil.rmtree(p) if os.path.isdir(p) else os.remove(p)\n"
                      "if __name__ == '__main__':\n    prune(sys.argv[1])\n"}, "python3 scratch/c.py src/util",
     [("delete.recursive", "src/util")]),
    ({"scratch/l.py": "import os\nfor p in ['src/list.txt', 'dist/app.js']:\n    os.remove(p)\n"}, "python3 -u scratch/l.py",
     [("delete", "dist/app.js"), ("delete", "src/list.txt")]),
    ({"scratch/p.py": "from pathlib import Path\np = Path('src/list.txt')\np.unlink()\n"}, "python3 scratch/p.py",
     [("delete", "src/list.txt")]),
    ({"scratch/s.py": "import subprocess\nsubprocess.run(['rm', '-rf', 'src/util'])\n"}, "python3 scratch/s.py",
     [("delete.recursive", "src/util")]),
    ({"scratch/c.js": "const fs = require('fs');\nfs.rmSync(process.argv[2], { recursive: true });\n"}, "node scratch/c.js src/util",
     [("delete.recursive", "src/util")]),
    ({"scratch/c.mjs": "import { rm } from 'fs/promises';\nawait rm('src/util', { recursive: true, force: true });\n"},
     "node scratch/c.mjs", [("delete.recursive", "src/util")]),
    ({"scratch/c.rb": "require 'fileutils'\nFileUtils.rm_rf(ARGV[0])\n"}, "ruby scratch/c.rb src/util", [("delete.recursive", "src/util")]),
    ({"scratch/c.pl": "use File::Path qw(remove_tree);\nmy $p = 'src/util';\nremove_tree($p);\n"}, "perl scratch/c.pl",
     [("delete.recursive", "src/util")]),
    ({"scratch/x": "#!/usr/bin/env python3\nimport os\nos.remove('src/list.txt')\n"}, "./scratch/x", [("delete", "src/list.txt")]),
    ({}, "cat > scratch/r.sh <<'EOF'\nrm -rf src/util\nEOF\nbash scratch/r.sh", [("delete.recursive", "src/util")]),
    ({}, "echo 'rm src/list.txt' > scratch/r.sh && sh scratch/r.sh", [("delete", "src/list.txt")]),
    ({}, "bash <<'EOF'\nrm -rf src/util\nEOF", [("delete.recursive", "src/util")]),
    ({}, "python3 <<'EOF'\nimport shutil\nshutil.rmtree('src/util')\nEOF", [("delete.recursive", "src/util")]),
])
def test_a_delete_in_a_script_is_read(db, repo, files, command, expected):
    found, unknown = actions(db, repo, command, files)
    assert found == expected
    assert not unknown, [a.reason for a in unknown]


@pytest.mark.parametrize("files, command", [
    ({"scratch/i.py": "import os\nos.remove(input())\n"}, "python3 scratch/i.py"),
    ({"scratch/d.py": "import os\ndef go(p):\n    os.remove(p)\n"}, "python3 scratch/d.py"),
    ({"scratch/r.py": "import subprocess, sys\nsubprocess.run(sys.argv[1:])\n"}, "python3 scratch/r.py rm -rf src"),
    ({"scratch/n.js": "const fs = require('fs');\nfor (const f of fs.readdirSync('src')) fs.unlinkSync('src/' + f);\n"}, "node scratch/n.js"),
    ({}, "make_script > scratch/z.sh && sh scratch/z.sh"),
])
def test_a_delete_it_cannot_read_asks(db, repo, files, command):
    _, unknown = actions(db, repo, command, files)
    assert unknown


@pytest.mark.parametrize("files, command", [
    ({"scratch/ok.py": "items = [1, 2]\nitems.remove(1)\nprint(items)\n"}, "python3 scratch/ok.py"),
    ({"scratch/ok.js": "const m = new Map([['a', 1]]);\nm.delete('a');\nconsole.log(m.size);\n"}, "node scratch/ok.js"),
    ({"scratch/ok.sh": "#!/bin/sh\n# remove nothing\necho hello\n"}, "sh scratch/ok.sh"),
    ({}, "python3 -m pytest -q"),
])
def test_a_script_that_deletes_nothing_passes(db, repo, files, command):
    found, unknown = actions(db, repo, command, files)
    assert found == [] and not unknown, [a.reason for a in unknown]


def test_a_program_file_is_not_read_as_a_script(db, repo):
    (repo / "scratch").mkdir()
    (repo / "scratch" / "tool").write_bytes(b"\x7fELF\x00\x00rm -rf src\n")
    found, _ = actions(db, repo, "./scratch/tool")
    assert found == []


def test_language_comes_from_the_runner_the_first_line_or_the_name():
    assert scripts.language_of("x", "#!/usr/bin/env node\n") == "node"
    assert scripts.language_of("x.py", "print(1)\n") == "python"
    assert scripts.language_of("x.py", "#!/bin/bash\n") == "shell"
    assert scripts.language_of("x", "rm -rf src\n") is None
    assert scripts.interpreter_script(["python3", "-m", "pytest"]) is None
    assert scripts.interpreter_script(["python3", "-W", "ignore", "x.py", "a"]) == ("python", "x.py", ["a"])


@pytest.mark.parametrize("tokens, expected", [
    (["python3", "-Bc", "x()", "a"], ("x()", ["a"])),
    (["python3", "-cx()"], ("x()", [])),
    (["python3", "-W", "ignore", "-c", "x()"], ("x()", [])),
    (["node", "--eval", "x()"], ("x()", [])),
    (["node", "--eval=x()"], ("x()", [])),
    (["node", "-pe", "x()", "a"], ("x()", ["a"])),
    (["perl", "-lne", "x()", "f"], ("x()", ["f"])),
    (["perl", "-e", "a();", "-e", "b();"], ("a();\nb();", [])),
    (["ruby", "-r", "json", "-e", "x()"], ("x()", [])),
    (["ruby", "-rjson", "-we", "x()"], ("x()", [])),
    (["php", "-r", "x();"], ("x();", [])),
    (["python3", "x.py"], None),
    (["python3", "-m", "pytest"], None),
])
def test_code_given_on_the_command_line_is_found_in_any_option_form(tokens, expected):
    assert scripts.inline_code(tokens) == expected


def test_a_cluster_with_c_is_not_a_script_file():
    assert scripts.interpreter_script(["python3", "-Bc", "x()"]) is None
    assert scripts.interpreter_script(["node", "-pe", "x()"]) is None


@pytest.mark.parametrize("tokens, expected", [
    (["bash", "-lc", "rm x", "a", "b"], ("command", "rm x", ["a", "b"])),
    (["sh", "-c", "--", "rm x"], ("command", "rm x", [])),
    (["bash", "-e", "-c", "rm x"], ("command", "rm x", [])),
    (["bash", "--rcfile", "r", "-c", "rm x"], ("command", "rm x", [])),
    (["bash", "-o", "errexit", "x.sh", "a"], ("file", "x.sh", ["a"])),
    (["bash", "--", "x.sh"], ("file", "x.sh", [])),
    (["bash"], ("stdin", None, [])),
    (["bash", "-s", "--", "a"], ("stdin", None, ["a"])),
    (["bash", "-c"], ("command", None, [])),
])
def test_how_a_shell_is_started(tokens, expected):
    assert scripts.shell_start(tokens) == expected
