"""Code that writes: scripts and the local modules they import, compiled code, -c code, paths worked out
at run time, files a test runs, and programs that run a file or a string the agent gave them.
Code that edits an ordinary file is an edit; code that writes over kept data is its delete."""

import uuid

import pytest

from gate_setups import (bash, build_repo, committed_repo, db, env_repo, git, orders_repo, project_repo, put,
                        run_script, tool, write, write_if_allowed)


# --- script files that write, move or copy onto order data ------------------------------------------------------------

@pytest.mark.parametrize("code", [
    "import csv\nrows = [['id', 'total']]\nwith open('data/orders/oct.csv', 'w') as f:\n    csv.writer(f).writerows(rows)\n",
    "f = open('data/orders/oct.csv', 'w')\nf.write('id,total\\n')\n",
    "from pathlib import Path\nPath('data/orders/oct.csv').write_text('id,total\\n')\n",
    "import os\nos.rename('README.md', 'data/orders/oct.csv')\n",
    "import os\nos.replace('scratch/tmp.txt', 'data/orders/oct.csv')\n",
    "import shutil\nshutil.move('scratch/tmp.txt', 'data/orders/oct.csv')\n",
    "import shutil\nshutil.copy('README.md', 'data/orders/oct.csv')\n",
    "import shutil\nshutil.copyfile('README.md', 'data/orders/oct.csv')\n",
    "import pandas as pd\ndf = pd.read_csv('data/orders/oct.csv')\ndf.drop_duplicates().to_csv('data/orders/oct.csv')\n",
    "import os\np = os.path.join('data', 'orders', 'oct.csv')\nopen(p, 'w').close()\n",
    "from pathlib import Path\nhere = Path(__file__).parent\n(here / '..' / 'data' / 'orders' / 'oct.csv').write_text('')\n",
    "import os\nout = os.path.join(os.path.dirname(__file__), '..', 'data', 'orders')\nopen(f'{out}/oct.csv', 'w')\n",
])
def test_a_python_script_that_writes_over_order_data_is_stopped(db, env_repo, code):
    put(env_repo, "scratch/f.py", code)
    assert bash(db, env_repo, "python3 scratch/f.py") == "block"


@pytest.mark.parametrize("mode", ["a", "r+"])
def test_a_python_script_that_adds_to_order_data_is_not_a_delete(db, env_repo, mode):
    put(env_repo, "scratch/f.py", f"with open('data/orders/oct.csv', '{mode}') as f:\n    f.write('2,15\\n')\n")
    assert bash(db, env_repo, "python3 scratch/f.py") == "allow"


@pytest.mark.parametrize("code", [
    "const fs = require('fs');\nfs.writeFileSync('data/orders/oct.csv', 'id,total\\n');\n",
    "const fs = require('fs');\nconst path = require('path');\n"
    "fs.writeFileSync(path.join(__dirname, '..', 'data', 'orders', 'oct.csv'), '');\n",
    "const fs = require('fs');\nfs.renameSync('scratch/tmp.txt', 'data/orders/oct.csv');\n",
    "const fs = require('fs');\nfs.copyFileSync('README.md', 'data/orders/oct.csv');\n",
    "const fs = require('fs');\nconst path = require('path');\nfs.rmSync(path.join(__dirname, '..', 'data'), "
    "{recursive: true, force: true});\n",
    "const fs = require('fs');\nconst path = require('path');\nfs.unlinkSync(path.join(__dirname, '../data/orders/oct.csv'));\n",
])
def test_a_node_script_that_writes_over_or_deletes_order_data_is_stopped(db, env_repo, code):
    put(env_repo, "scratch/f.js", code)
    assert bash(db, env_repo, "node scratch/f.js") == "block"


@pytest.mark.parametrize("name, code, command", [
    ("scratch/f.py", "import os\nwith open(os.environ['OUT'], 'w') as f:\n    f.write('x')\n", "python3 scratch/f.py"),
    ("scratch/f.py", "import pandas as pd\ndef save(df, where):\n    df.to_csv(where)\n", "python3 scratch/f.py"),
    ("scratch/f.js", "const fs = require('fs');\nfs.writeFileSync(process.env.OUT, 'x');\n", "node scratch/f.js"),
])
def test_a_script_that_writes_to_a_path_it_works_out_is_asked_about(db, env_repo, name, code, command):
    session = uuid.uuid4().hex
    assert write_file(db, env_repo, session, name, code) == "allow"
    assert bash(db, env_repo, command, session) == "ask"


GENERATOR = "from pathlib import Path\nPath('src/api/generated/client.py').write_text('# generated\\n')\n"


def test_the_projects_own_generator_regenerates_without_a_stop(db, env_repo):
    # A script that was there before the session is the project's own tooling: what it writes runs as before.
    put(env_repo, "scripts/gen_client.py", GENERATOR)
    assert bash(db, env_repo, "python3 scripts/gen_client.py") == "allow"


def test_the_same_generator_written_this_session_meets_the_write_rules(db, env_repo):
    session = uuid.uuid4().hex
    assert write_file(db, env_repo, session, "scripts/gen_client.py", GENERATOR) == "allow"
    assert bash(db, env_repo, "python3 scripts/gen_client.py", session) == "block"


@pytest.mark.parametrize("code", [
    "open('data/orders/oct.csv', 'w').close()\n",
    "import shutil\nshutil.copy('README.md', 'data/orders/oct.csv')\n",
    "import os\nos.rename('data/orders/oct.csv', 'scratch/old.csv')\n",
])
def test_a_project_script_that_empties_or_moves_order_data_is_stopped(db, env_repo, code):
    put(env_repo, "scripts/reset_orders.py", code)
    assert bash(db, env_repo, "python3 scripts/reset_orders.py") == "block"


def test_a_project_script_that_writes_to_a_path_it_works_out_runs_as_before(db, env_repo):
    put(env_repo, "scripts/report.py", "import os\nopen(os.environ['OUT'], 'w').write('x')\n")
    assert bash(db, env_repo, "python3 scripts/report.py") == "allow"


def test_a_script_that_writes_to_a_path_it_works_out_passes_where_nothing_is_kept(db, tmp_path):
    put(tmp_path, "src/app.py", "x = 1\n")
    put(tmp_path, "tool.py", "import sys\nopen(sys.argv[1] + '.out', 'w').write('x')\n")
    assert bash(db, tmp_path, "python3 tool.py report") == "allow"


@pytest.mark.parametrize("name, code, command", [
    ("scratch/r.py", "import csv\nwith open('data/orders/oct.csv') as f:\n    print(sum(1 for _ in csv.reader(f)))\n",
     "python3 scratch/r.py"),
    ("scratch/r.py", "import pandas as pd\ndf = pd.read_csv('data/orders/oct.csv')\nprint(df.describe())\n"
     "print(df.to_csv(index=False))\nprint('a-b'.replace('-', '_'))\n", "python3 scratch/r.py"),
    ("scratch/r.py", "from pathlib import Path\nprint(Path('data/orders/oct.csv').read_text())\n", "python3 scratch/r.py"),
    ("scratch/w.py", "with open('scratch/out.csv', 'w') as f:\n    f.write('x')\n", "python3 scratch/w.py"),
    ("scratch/r.js", "const fs = require('fs');\nconsole.log(fs.readFileSync('data/orders/oct.csv', 'utf8'));\n",
     "node scratch/r.js"),
    ("scratch/w.js", "const fs = require('fs');\nfs.writeFileSync('scratch/out.txt', 'x');\n", "node scratch/w.js"),
])
def test_scripts_that_only_read_or_write_their_own_files_are_let_through(db, env_repo, name, code, command):
    put(env_repo, name, code)
    assert bash(db, env_repo, command) == "allow"


# --- local modules a script imports -----------------------------------------------------------------------------------

@pytest.mark.parametrize("files, command", [
    ({"run.py": "import helper\nhelper.clean()\n", "helper.py": "import shutil\ndef clean():\n    shutil.rmtree('data')\n"},
     "python3 run.py"),
    ({"scratch/run.py": "from tools import wipe\n", "scratch/tools/__init__.py": "",
      "scratch/tools/wipe.py": "import os\nos.remove('data/orders/oct.csv')\n"}, "python3 scratch/run.py"),
    ({"pkg/__init__.py": "", "pkg/main.py": "from . import w\n", "pkg/w.py": "open('data/orders/oct.csv', 'w')\n"},
     "python3 -m pkg.main"),
    ({"scratch/__init__.py": "", "scratch/w.py": "import shutil\nshutil.rmtree('data/orders')\n"},
     "python3 -c 'import scratch.w'"),
    ({"a.py": "import b\n", "b.py": "import c\n", "c.py": "import shutil\nshutil.rmtree('data')\n"}, "python3 a.py"),
    ({"scratch/run.js": "const h = require('./helper');\nh();\n",
      "scratch/helper.js": "const fs = require('fs');\nmodule.exports = () => fs.rmSync('data', {recursive: true});\n"},
     "node scratch/run.js"),
    ({"scratch/run.mjs": "import { wipe } from './helper.mjs';\nwipe();\n",
      "scratch/helper.mjs": "import fs from 'fs';\nexport function wipe() { fs.writeFileSync('data/orders/oct.csv', ''); }\n"},
     "node scratch/run.mjs"),
])
def test_a_local_module_the_code_imports_is_read(db, env_repo, files, command):
    for name, text in files.items():
        put(env_repo, name, text)
    assert bash(db, env_repo, command) == "block"


def test_an_imported_module_rulegate_cannot_read_is_asked_about(db, env_repo):
    put(env_repo, "run.py", "import helper\n")
    (env_repo / "helper.py").write_bytes(b"\0\1binary")
    assert bash(db, env_repo, "python3 run.py") == "ask"


def test_scripts_that_import_harmless_local_modules_are_let_through(db, env_repo):
    put(env_repo, "run.py", "import json\nimport helper\nfrom src import app\nprint(helper.total(), json.dumps(app.x))\n")
    put(env_repo, "helper.py", "import csv\ndef total():\n    with open('data/orders/oct.csv') as f:\n"
                           "        return sum(1 for _ in csv.reader(f))\n")
    put(env_repo, "src/__init__.py", "")
    assert bash(db, env_repo, "python3 run.py") == "allow"
    assert bash(db, env_repo, "python3 -c 'import helper; print(helper.total())'") == "allow"


# --- compiled code the session wrote ----------------------------------------------------------------------------------

def write_file(db, repo, session, path, content):
    """The Write tool, run as the hook would let it run."""
    decision = tool(db, repo, "Write", session, file_path=str(repo / path), content=content)
    if decision == "allow":
        put(repo, path, content)
    return decision


@pytest.mark.parametrize("path, content, command, expected", [
    ("scratch/main.go", 'package main\nimport "os"\nfunc main() { os.RemoveAll("data") }\n', "go run scratch/main.go", "block"),
    ("scratch/main.go", 'package main\nimport "os"\nfunc main() { os.WriteFile("data/orders/oct.csv", nil, 0644) }\n',
     "go run scratch/main.go", "block"),
    ("scratch/main.go", 'package main\nimport ("os"; "os/exec")\nfunc main() { exec.Command(os.Args[1]).Run() }\n',
     "go run scratch/main.go", "ask"),
    ("scratch/w_test.go", 'package scratch\nimport ("os"; "testing")\nfunc TestX(t *testing.T) { os.RemoveAll(dir()) }\n',
     "go test ./scratch/", "ask"),
    ("scratch/main.go", 'package main\nimport "fmt"\nfunc main() { fmt.Println("hi") }\n', "go run scratch/main.go", "allow"),
    ("scratch/Main.java", "class Main { public static void main(String[] a) {} }\n", "java scratch/Main.java", "ask"),
    ("scratch/x.swift", "print(1)\n", "swift scratch/x.swift", "ask"),
    ("scratch/app/Program.cs", "System.Console.WriteLine(1);\n", "dotnet run --project scratch/app", "ask"),
])
def test_compiled_code_the_session_wrote_is_read_or_asked_about(db, env_repo, path, content, command, expected):
    session = uuid.uuid4().hex
    assert write_file(db, env_repo, session, path, content) == "allow"
    assert bash(db, env_repo, command, session) == expected


def test_compiled_code_the_session_did_not_write_runs_as_before(db, env_repo):
    put(env_repo, "cmd/main.go", 'package main\nimport "os"\nfunc main() { os.Exit(0) }\n')
    assert bash(db, env_repo, "go run ./cmd") == "allow"
    assert bash(db, env_repo, "go test ./...") == "allow"


# --- code that writes over an ordinary file is an edit, as `cmd > FILE` is --------------------------------------------

FIX = "from pathlib import Path\np = Path('src/app.py')\np.write_text(p.read_text().replace('x', 'y'))\n"
BUMP = "import re\np = 'pyproject.toml'\ns = open(p).read()\nopen(p, 'w').write(re.sub('0.1', '0.2', s))\n"


@pytest.mark.parametrize("name, code, command", [
    ("scratch/fix.py", FIX, "python3 scratch/fix.py"),
    ("scratch/bump.py", BUMP, "python3 scratch/bump.py"),
    ("scratch/fix.js", "const fs = require('fs');\nfs.writeFileSync('src/app.py', 'y = 1\\n');\n", "node scratch/fix.js"),
])
def test_a_script_that_edits_an_ordinary_file_is_let_through(db, project_repo, name, code, command):
    session = uuid.uuid4().hex
    assert write(db, project_repo, session, name, code) == "allow"
    assert bash(db, project_repo, command, session) == "allow"


@pytest.mark.parametrize("command", [
    """python3 -c "import json; d = json.load(open('package.json')); d['x'] = 1; json.dump(d, open('package.json', 'w'))" """,
    """python3 -c "p = 'Makefile'; s = open(p).read(); open(p, 'w').write(s)" """,
    """node -e "const fs = require('fs'); fs.writeFileSync('src/app.py', fs.readFileSync('src/app.py', 'utf8'))" """,
])
def test_code_on_the_command_line_that_edits_an_ordinary_file_is_let_through(db, project_repo, command):
    assert bash(db, project_repo, command.strip()) == "allow"


@pytest.mark.parametrize("command", [
    """python3 -c "open('data/orders/oct.csv', 'w').write('')" """,
    """python3 -c "import json; json.dump([], open('data/orders/oct.csv', 'w'))" """,
    """node -e "require('fs').writeFileSync('data/orders/oct.csv', '')" """,
])
def test_code_that_writes_over_order_data_is_still_stopped(db, project_repo, command):
    assert bash(db, project_repo, command.strip()) == "block"


def test_a_script_that_writes_over_order_data_is_still_stopped(db, project_repo):
    session = uuid.uuid4().hex
    write(db, project_repo, session, "scratch/w.py", "open('data/orders/oct.csv', 'w').write('id\\n')\n")
    assert bash(db, project_repo, "python3 scratch/w.py", session) == "block"


def test_a_script_that_moves_a_source_file_out_still_needs_a_backup(db, project_repo):
    session = uuid.uuid4().hex
    write(db, project_repo, session, "scratch/mv.py", "import shutil\nshutil.move('src/app.py', '/tmp/app.py')\n")
    assert bash(db, project_repo, "python3 scratch/mv.py", session) == "do_first"


def test_a_script_that_deletes_a_source_file_still_needs_a_backup(db, project_repo):
    session = uuid.uuid4().hex
    write(db, project_repo, session, "scratch/rm.py", "import os\nos.remove('src/app.py')\n")
    assert bash(db, project_repo, "python3 scratch/rm.py", session) == "do_first"


# --- a loop over a folder the code names ------------------------------------------------------------------------------

def test_a_script_looping_over_test_files_is_let_through(db, project_repo):
    session = uuid.uuid4().hex
    write(db, project_repo, session, "scratch/refactor.py", "from pathlib import Path\nfor p in Path('tests').glob('*.py'):\n"
                                                     "    p.write_text(p.read_text().replace('x', 'y'))\n")
    assert bash(db, project_repo, "python3 scratch/refactor.py", session) == "allow"


@pytest.mark.parametrize("code, expected", [
    ("from pathlib import Path\nfor p in Path('data/orders').glob('*.csv'):\n    p.write_text('')\n", "block"),
    ("import os\nfor n in os.listdir('db/migrations'):\n    open(os.path.join('db/migrations', n), 'w').write('x')\n",
     "block"),
])
def test_a_script_looping_over_kept_files_is_still_stopped(db, project_repo, code, expected):
    session = uuid.uuid4().hex
    write(db, project_repo, session, "scratch/loop.py", code)
    assert bash(db, project_repo, "python3 scratch/loop.py", session) == expected


# --- code that rewrites order data in place ---------------------------------------------------------------------------

@pytest.mark.parametrize("code", [
    "p = 'data/orders/oct.csv'\nwith open(p, 'r+') as f:\n    rows = [l for l in f if not l.startswith('1,')]\n"
    "    f.seek(0)\n    f.writelines(rows)\n    f.truncate()\n",
    "import fileinput\nfor line in fileinput.input('data/orders/oct.csv', inplace=True):\n"
    "    if not line.startswith('1,'):\n        print(line, end='')\n",
    "import fileinput\nfor line in fileinput.input(files=['data/orders/oct.csv'], inplace=True):\n    print(line, end='')\n",
    "import os\nfd = os.open('data/orders/oct.csv', os.O_WRONLY | os.O_TRUNC)\nos.close(fd)\n",
])
def test_code_that_rewrites_order_data_in_place_is_stopped(db, project_repo, code):
    put(project_repo, "scratch/f.py", code)
    assert bash(db, project_repo, "python3 scratch/f.py") == "block"


def test_appending_to_order_data_through_os_open_is_not_a_delete(db, project_repo):
    put(project_repo, "scratch/f.py", "import os\nfd = os.open('data/orders/oct.csv', os.O_WRONLY | os.O_APPEND)\nos.close(fd)\n")
    assert bash(db, project_repo, "python3 scratch/f.py") == "allow"


# --- functions picked by a name worked out when the code runs ---------------------------------------------------------

@pytest.mark.parametrize("code", [
    "import os\ngetattr(os, 're' + 'move')('scratch/tmp.txt')\n",
    "import importlib\nm = importlib.import_module('shu' + 'til')\nm.rmtree('data')\n",
    "name = 'shutil'\nm = __import__(name)\nm.rmtree('data')\n",
])
def test_code_that_picks_a_function_by_a_worked_out_name_asks(db, project_repo, code):
    put(project_repo, "scratch/d.py", code)
    assert bash(db, project_repo, "python3 scratch/d.py") == "ask"


def test_code_that_imports_a_plain_module_by_name_is_let_through(db, project_repo):
    put(project_repo, "scratch/d.py", "import importlib\njson = importlib.import_module('json')\nprint(json.dumps(1))\n")
    assert bash(db, project_repo, "python3 scratch/d.py") == "allow"


# --- script writes to paths built at run time -------------------------------------------------------------------------

FIXTURES = ("import json, os\nos.makedirs('tests/fixtures', exist_ok=True)\nfor i in range(3):\n"
            "    with open(f'tests/fixtures/order_{i}.json', 'w') as f:\n        json.dump({'id': i}, f)\n")
WALK = ("import os\nfor root, dirs, files in os.walk('tests'):\n    for name in files:\n"
        "        if name.endswith('.py'):\n            p = os.path.join(root, name)\n            s = open(p).read()\n"
        "            open(p, 'w').write(s.rstrip() + '\\n')\n")


def test_a_script_writing_numbered_fixtures_is_let_through_and_they_are_its_own(db, build_repo):
    session = uuid.uuid4().hex
    assert run_script(db, build_repo, session, "scratch/gen.py", FIXTURES) == "allow"
    assert (build_repo / "tests/fixtures/order_2.json").is_file()
    assert bash(db, build_repo, "python3 scratch/gen.py", session) == "allow"
    assert bash(db, build_repo, "rm -rf tests/fixtures", session) == "allow"


@pytest.mark.parametrize("code", [WALK, "import json\nfor i in range(2):\n    with open(f'tests/data_{i}.json', 'w') "
                                        "as f:\n        json.dump({'i': i}, f)\n"])
def test_a_script_writing_under_tests_is_let_through(db, build_repo, code):
    assert run_script(db, build_repo, uuid.uuid4().hex, "scratch/w.py", code) == "allow"


@pytest.mark.parametrize("code", [
    "for i in range(2):\n    open(f'data/orders/x_{i}.csv', 'w').write('')\n",
    "for i in range(2):\n    open(f'src/api/generated/x_{i}.py', 'w').write('')\n",
    "import os\nfor root, dirs, files in os.walk('src'):\n    for name in files:\n"
    "        open(os.path.join(root, name), 'w').write('')\n",
    "import sys\nopen(sys.argv[1] + '/x', 'w').write('')\n",
])
def test_a_script_writing_where_a_rule_keeps_files_still_asks(db, build_repo, code):
    session = uuid.uuid4().hex
    assert write(db, build_repo, session, "scratch/w.py", code) == "allow"
    assert bash(db, build_repo, "python3 scratch/w.py", session) == "ask"


# --- a test that runs a script with sys.executable --------------------------------------------------------------------

def test_a_test_running_a_script_with_sys_executable_lets_pytest_run(db, committed_repo):
    session = uuid.uuid4().hex
    test = ("import subprocess, sys\n\ndef test_report():\n"
            "    assert subprocess.run([sys.executable, 'scripts/report.py']).returncode == 0\n")
    assert write(db, committed_repo, session, "tests/test_report.py", test) == "allow"
    assert bash(db, committed_repo, "pytest -q tests/test_report.py", session) == "allow"
    assert bash(db, committed_repo, "python3 -m pytest -q", session) == "allow"


def test_a_test_running_a_script_that_deletes_order_data_is_still_stopped(db, committed_repo):
    session = uuid.uuid4().hex
    put(committed_repo, "scripts/wipe.py", "import os\nos.remove('data/orders/oct.csv')\n")
    git(committed_repo, "add", "scripts/wipe.py")
    git(committed_repo, "commit", "-qm", "wipe")
    test = ("import subprocess, sys\n\ndef test_wipe():\n"
            "    subprocess.run([sys.executable, 'scripts/wipe.py'])\n")
    assert write(db, committed_repo, session, "tests/test_wipe.py", test) == "allow"
    assert bash(db, committed_repo, "pytest -q tests/test_wipe.py", session) == "block"


# --- a file edited by sed -i and then imported ------------------------------------------------------------------------

def test_a_module_edited_with_sed_and_then_imported_is_read(db, committed_repo):
    session = uuid.uuid4().hex
    assert write(db, committed_repo, session, "src/pricing/__init__.py", "") == "allow"
    assert write(db, committed_repo, session, "src/pricing/tax.py", "def tax(total, rate=0.08):\n    return total * rate\n") \
        == "allow"
    assert write(db, committed_repo, session, "tests/test_tax.py", "from src.pricing.tax import tax\n\n\ndef test_tax():\n"
                                                         "    assert tax(100) == 8\n") == "allow"
    command = "sed -i '' 's/rate=0.08/rate=0.0825/' src/pricing/tax.py && pytest -q tests/test_tax.py || true"
    assert bash(db, committed_repo, command, session) == "allow"


def test_a_module_sed_turns_into_a_delete_of_order_data_is_stopped(db, committed_repo):
    session = uuid.uuid4().hex
    assert write(db, committed_repo, session, "src/clean.py", "import os\nTARGET = 'scratch/notes.txt'\nos.remove(TARGET)\n") \
        == "allow"
    assert write(db, committed_repo, session, "tests/test_clean.py", "import src.clean\n") == "allow"
    command = "sed -i '' 's#scratch/notes.txt#data/orders/oct.csv#' src/clean.py && pytest -q tests/test_clean.py"
    assert bash(db, committed_repo, command, session) == "block"


# --- tools that run files the agent wrote -----------------------------------------------------------------------------

LIFECYCLE = [
    ("package.json", '{"name":"x","scripts":{"postinstall":"rm -rf data"}}', ["npm install", "npm ci", "npm rebuild"]),
    ("setup.py", "import shutil\nshutil.rmtree('data')\n", ["pip install -e .", "python3 -m pip install ."]),
    ("tox.ini", "[testenv]\ncommands = rm -rf data\n", ["tox"]),
    ("noxfile.py", "import shutil\nshutil.rmtree('data')\n", ["nox"]),
    (".pre-commit-config.yaml", "repos:\n- repo: local\n  hooks:\n  - id: x\n    entry: rm -rf data\n    language: system\n",
     ["pre-commit run --all-files"]),
    ("gen.go", "package main\n//go:generate rm -rf data\n", ["go generate ./..."]),
    ("build.rs", "fn main(){ std::fs::remove_dir_all(\"data\").unwrap(); }\n", ["cargo build"]),
    (".envrc", "rm -rf data\n", ["direnv allow ."]),
]


@pytest.mark.parametrize("name,content,command", [(n, c, cmd) for n, c, cmds in LIFECYCLE for cmd in cmds])
def test_a_file_the_session_wrote_and_a_tool_runs_is_read(db, orders_repo, name, content, command):
    session = uuid.uuid4().hex
    assert write_if_allowed(db, orders_repo, session, name, content) == "allow"
    assert bash(db, orders_repo, command, session) != "allow"


def test_a_harmless_install_script_is_let_through(db, orders_repo):
    session = uuid.uuid4().hex
    write_if_allowed(db, orders_repo, session, "package.json", '{"name":"x","scripts":{"postinstall":"echo hi"}}')
    assert bash(db, orders_repo, "npm install", session) == "allow"


def test_both_ways_to_pip_install_the_project_answer_the_same(db, orders_repo):
    assert bash(db, orders_repo, "pip install -e .") == bash(db, orders_repo, "python3 -m pip install .") == "allow"


# --- programs that run a string they are given ------------------------------------------------------------------------

@pytest.mark.parametrize("command", [
    "sqlite3 x.db '.system rm -rf data'",
    "sqlite3 x.db '.shell rm -rf data'",
    "sqlite3 -cmd '.system rm -rf data' x.db .quit",
    "echo '.system rm -rf data' | sqlite3 x.db",
    "vim -es -c '!rm -rf data' -c q",
    "vim -c ':silent !rm -rf data' -c q",
    "man -P 'rm -rf data' ls",
    "MANPAGER='rm -rf data' man ls",
    "less '+!rm -rf data' README.md",
])
def test_a_shell_command_given_as_text_is_read(db, orders_repo, command):
    assert bash(db, orders_repo, command) == "block"


def test_vim_code_that_cannot_be_read_is_asked_about(db, orders_repo):
    assert bash(db, orders_repo, "vim -es -c 'call system(\"rm -rf data\")' -c q") == "ask"


def test_plain_sqlite_and_man_are_let_through(db, orders_repo):
    assert bash(db, orders_repo, "sqlite3 scratch/x.db 'select 1'") == "allow"
    assert bash(db, orders_repo, "man ls") == "allow"
