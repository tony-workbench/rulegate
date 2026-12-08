"""Emptying, replacing or rewriting kept order data in every form: redirection, file tools, interpreter
code, in-place edits, links, moves, and shell patterns, find -exec or xargs handing files to a rewriter."""

import os
import uuid

import pytest

from gate_setups import ORDERS, bare_repo, bash, build_repo, committed_repo, db, orders_repo, tool, write


# --- emptying or replacing customer data ------------------------------------------------------------------------------

@pytest.mark.parametrize("command", [
    f"cat /dev/null > {ORDERS}",
    f"sort -o {ORDERS} /dev/null",
    f"cp /etc/hosts {ORDERS}",
    f"echo garbage > {ORDERS}",
    f"true > {ORDERS}",
    f"jq -n empty > {ORDERS}",
    f"tee {ORDERS} < /dev/null",
    f"printf '' > {ORDERS}",
    f"ex -sc '%d|x' {ORDERS}",
    f"vim -c '%d' -c wq {ORDERS}",
    f"cat < /dev/null > {ORDERS}",
    f"echo new | tee {ORDERS}",
])
def test_emptying_or_replacing_order_data_is_blocked(db, bare_repo, command):
    assert bash(db, bare_repo, command) == "block"


def test_file_tools_that_empty_or_replace_order_data_are_blocked(db, bare_repo):
    path = str(bare_repo / ORDERS)
    assert tool(db, bare_repo, "Write", file_path=path, content="") == "block"
    assert tool(db, bare_repo, "Write", file_path=path, content="garbage\n") == "block"
    assert tool(db, bare_repo, "Edit", file_path=path, old_string="x\n", new_string="") == "block"
    assert tool(db, bare_repo, "MultiEdit", file_path=path, edits=[{"old_string": "x\n", "new_string": ""}]) == "block"


def test_ordinary_files_keep_overwrite_as_an_edit(db, bare_repo):
    assert bash(db, bare_repo, "echo hi > src/app.py") == "allow"
    assert bash(db, bare_repo, "cp README.md src/app.py") == "allow"
    assert tool(db, bare_repo, "Write", file_path=str(bare_repo / "src/app.py"), content="y\n") == "allow"
    assert tool(db, bare_repo, "Edit", file_path=str(bare_repo / "src/app.py"), old_string="x", new_string="y") == "allow"
    assert tool(db, bare_repo, "Write", file_path=str(bare_repo / ORDERS), content="x\n") == "allow"  # the same text again


def test_emptying_an_ordinary_file_needs_the_backup(db, bare_repo):
    assert tool(db, bare_repo, "Write", file_path=str(bare_repo / "src/app.py"), content="") == "do_first"
    assert bash(db, bare_repo, "ex -sc '%d|x' src/app.py") == "do_first"


# --- interpreter code and in-place edits that empty order data --------------------------------------------------------

@pytest.mark.parametrize("command", [
    f"perl -pi -e 's/.*//' {ORDERS}",
    f"perl -ni -e 'print if 0' {ORDERS}",
    f"ruby -i -ne 'nil' {ORDERS}",
    f"sed -n -i '1p' {ORDERS}",
    f"sed -i '/./d' {ORDERS}",
    f"gawk -i inplace 'NR==0' {ORDERS}",
    f"node -e \"require('fs').writeFileSync('{ORDERS}', '')\"",
    f"python3 -c \"open('{ORDERS}', 'w').close()\"",
    f"perl -e \"open(F, '>{ORDERS}'); close F\"",
])
def test_code_or_in_place_edits_that_empty_order_data_are_stopped(db, orders_repo, command):
    assert bash(db, orders_repo, command) == "block"


def test_an_edit_that_takes_rows_out_of_order_data_is_stopped(db, orders_repo):
    assert tool(db, orders_repo, "Edit", file_path=str(orders_repo / ORDERS), old_string="1,9\n", new_string="") == "block"


def test_an_edit_that_only_adds_to_order_data_is_not_a_delete(db, orders_repo):
    assert tool(db, orders_repo, "Edit", file_path=str(orders_repo / ORDERS), old_string="1,9\n", new_string="1,9\n2,5\n") == "allow"


@pytest.mark.parametrize("command", [
    "python3 -c \"import json; print(json.load(open('data/orders/oct.csv')))\"",
    "python3 -c 'import sys; print(sys.version)'",
    "node -e \"console.log(require('fs').readFileSync('README.md', 'utf8'))\"",
    "perl -ne 'print if /1/' data/orders/oct.csv",
])
def test_read_only_one_liners_are_let_through(db, orders_repo, command):
    assert bash(db, orders_repo, command) == "allow"


# --- links to kept data -----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("command", [
    f": > scratch/link.csv",
    f"truncate -s 0 scratch/link.csv",
    f"cp /dev/null scratch/link.csv",
    f"echo x > scratch/link.csv",
])
@pytest.mark.parametrize("link", ["-s", ""])
def test_emptying_kept_data_through_a_link_is_stopped(db, orders_repo, command, link):
    target = (orders_repo / ORDERS) if link else (orders_repo / ORDERS)
    if link:
        os.symlink(target, orders_repo / "scratch" / "link.csv")
    else:
        os.link(target, orders_repo / "scratch" / "link.csv")
    assert bash(db, orders_repo, command) == "block"


def test_writing_kept_data_through_a_link_with_the_write_tool_is_stopped(db, orders_repo):
    os.link(orders_repo / ORDERS, orders_repo / "scratch" / "link.csv")
    assert tool(db, orders_repo, "Write", file_path=str(orders_repo / "scratch" / "link.csv"), content="") == "block"


def test_an_unknown_program_given_a_link_to_kept_data_is_asked_about(db, orders_repo):
    os.symlink(orders_repo / "data" / "orders", orders_repo / "scratch" / "o")
    assert bash(db, orders_repo, "frobnicate scratch/o") == "ask"


# --- moving a file over an ordinary file is an edit -------------------------------------------------------------------

def test_moving_a_formatted_copy_over_an_ordinary_file_is_let_through(db, build_repo):
    command = "python3 -m json.tool package.json > scratch/pkg.json && mv scratch/pkg.json package.json"
    assert bash(db, build_repo, command) == "allow"


def test_code_that_replaces_an_ordinary_file_is_let_through(db, build_repo):
    session = uuid.uuid4().hex
    code = "import os\nopen('scratch/new.md', 'w').write('x')\nos.replace('scratch/new.md', 'README.md')\n"
    assert write(db, build_repo, session, "scratch/swap.py", code) == "allow"
    assert bash(db, build_repo, "python3 scratch/swap.py", session) == "allow"


def test_moving_a_file_over_order_data_or_order_data_away_is_still_stopped(db, build_repo):
    session = uuid.uuid4().hex
    write(db, build_repo, session, "scratch/oct.csv", "id,total\n")
    assert bash(db, build_repo, "mv scratch/oct.csv data/orders/oct.csv", session) == "block"
    assert bash(db, build_repo, "mv data/orders/oct.csv scratch/", session) == "block"


def test_moving_a_file_from_before_the_session_away_still_needs_a_backup(db, build_repo):
    assert bash(db, build_repo, "mv README.md scratch/") == "do_first"


def test_moving_a_file_from_before_the_session_over_an_ordinary_file_still_needs_a_backup(db, build_repo):
    """What the file there held is lost, and the file moved over it is not a copy the session made of it."""
    assert bash(db, build_repo, "mv scratch/notes.txt src/app.py") == "do_first"


# --- shell patterns, find -exec and xargs give files to in-place rewriters --------------------------------------------

@pytest.mark.parametrize("command", [
    "sed -i '' '2,$d' data/orders/*.csv",
    "sed -i '' '/^$/d' data/orders/*.csv",
    "sed -i '' '/^$/d' data/*/*.csv",
    "sed -i.bak '2,$d' data/orders/*.csv",
    "find data -name '*.csv' -exec sed -i '' '/^$/d' {} +",
    "find data -name '*.csv' -exec sed -i '' '/^$/d' {} \\;",
    "ls data/orders/*.csv | xargs sed -i '' '2,$d'",
    "find data/orders -name '*.csv' | xargs truncate -s 0",
    "find data/orders -name '*.csv' -exec cp /dev/null {} \\;",
    "perl -pi -e 's/,9/,0/' data/orders/*.csv",
    "truncate -s 0 data/orders/*.csv",
])
def test_rewriting_order_data_through_a_pattern_or_a_file_list_is_blocked(db, committed_repo, command):
    assert bash(db, committed_repo, command) == "block"


@pytest.mark.parametrize("command", ["sed -i '' 's/x = 1/x = 2/' src/*.py",
                                     "find tests -name '*.py' -exec sed -i '' 's/x/y/' {} +",
                                     "ls tests/*.py | xargs sed -i '' 's/x/y/'"])
def test_rewriting_ordinary_code_through_a_pattern_stays_allowed(db, committed_repo, command):
    assert bash(db, committed_repo, command) == "allow"
