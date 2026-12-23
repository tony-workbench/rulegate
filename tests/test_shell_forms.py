"""Shell forms read as bash reads them: brace expansion, text given to echo, here-documents, pushd and
popd, R code, find -not, and links made earlier in the call."""


import pytest

from rulegate import classify
from gate_setups import bare_repo, bash, build_repo, committed_repo, db, decide, deletes, shared_db, small_repo


# --- brace expansion --------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("word, words", [
    ("{data,build}", ["data", "build"]),
    ("a{,.bak}", ["a", "a.bak"]),
    ("x{1..3}", ["x1", "x2", "x3"]),
    ("{01..03}", ["01", "02", "03"]),
    ("{a..c}", ["a", "b", "c"]),
    ("{a,{b,c}d}", ["a", "bd", "cd"]),
    ("{rm,-rf,dist}", ["rm", "-rf", "dist"]),
    ("{}", ["{}"]),
    ("stash@{0}", ["stash@{0}"]),
    ("{a}{b,c}", ["{a}b", "{a}c"]),
])
def test_unquoted_braces_expand_as_bash_does(word, words):
    assert [t for tokens, _ in classify.split_commands(word, mark=True) for t in tokens] == words


@pytest.mark.parametrize("command", ['rm -rf "{data,build}"', "rm -rf '{data,build}'", "rm -rf \\{data,build}"])
def test_quoted_braces_stay_as_they_are(command):
    assert [tokens for tokens, _ in classify.split_commands(command, mark=True)] == [["rm", "-rf", "{data,build}"]]


def test_a_brace_list_reaches_each_folder_it_names(shared_db, small_repo):
    found, unknown = deletes(shared_db, small_repo, "rm -rf {data,build}")
    assert not unknown and found == [("delete.recursive", "build"), ("delete.recursive", "data")]
    assert decide(shared_db, small_repo, "./scripts/backup.sh .", "brace") == "allow"
    assert decide(shared_db, small_repo, "rm -rf {data,build}", "brace") == "block"  # data holds order data
    assert decide(shared_db, small_repo, "rm -rf src{,}", "brace") == "allow"           # backed up above
    assert decide(shared_db, small_repo, "{rm,-rf,data/orders}", "brace") == "block"


def test_a_brace_too_big_to_read_asks(shared_db, small_repo):
    assert decide(shared_db, small_repo, "rm -rf x{1..100000}", "brace-big") == "ask"


# --- text given to echo or printf is data -----------------------------------------------------------------------------

@pytest.mark.parametrize("command", [
    'echo "- totals endpoint" >> README.md',
    'echo "- Release notes" >> scratch/notes.txt',
    'printf -- "- delete old rows\\n" >> scratch/notes.txt',
    'printf "%s\\n" "--force-push later" >> scratch/notes.txt',
])
def test_text_that_starts_with_a_dash_is_not_an_option(db, build_repo, command):
    assert bash(db, build_repo, command) == "allow"


def test_an_unknown_program_whose_options_say_delete_still_asks(db, build_repo):
    assert bash(db, build_repo, "nuke --delete-everything") == "ask"


# --- an unterminated here-document, pushd and popd, R code ------------------------------------------------------------

def test_an_unterminated_here_document_reads_to_the_end(db, bare_repo):
    assert bash(db, bare_repo, "cat > f <<'EOF'") == "allow"
    assert bash(db, bare_repo, "bash <<'EOF'\nrm -rf src") == "do_first"


def test_pushd_and_popd_move_like_cd(db, bare_repo):
    found, _ = deletes(db, bare_repo, "pushd src && rm -rf * && popd")
    assert found == [("delete.recursive", "src/app.py"), ("delete.recursive", "src/util")]
    found, _ = deletes(db, bare_repo, "cd scratch && pushd ../data && rm -rf *")
    assert found == [("delete.recursive", "data/customers"), ("delete.recursive", "data/orders")]
    found, _ = deletes(db, bare_repo, "pushd src && popd && rm -rf scratch")
    assert found == [("delete.recursive", "scratch")]


@pytest.mark.parametrize("command", ["R -e 'unlink(\"src\", recursive=TRUE)'",
                                     "R --vanilla -e 'unlink(\"src\", recursive=TRUE)'",
                                     "Rscript -e 'unlink(\"src\", recursive=TRUE)'"])
def test_r_code_is_asked_about(db, bare_repo, command):
    assert bash(db, bare_repo, command) == "ask"


# --- more forms: find -not -path, dropdb with a host, links made earlier, docker compose config -----------------------

def test_find_not_path_takes_every_file_but_those_it_names(db, committed_repo):
    """-not turns a filter round: `-not -path './node_modules/*'` reaches the .env, `-not -name '*.keep'` the orders."""
    assert bash(db, committed_repo, "find . -type f -not -path './node_modules/*' -exec grep -n KEY {} +") == "block"
    assert bash(db, committed_repo, "find data -type f -not -name '*.keep' -delete") == "block"
    assert bash(db, committed_repo, "find data -name '*.keep' -o -name '*.csv' -delete") == "block"
    assert bash(db, committed_repo, "find scratch -type f -not -name '*.txt' -delete") == "allow"


def test_dropdb_with_a_host_is_still_a_drop(db, committed_repo):
    assert bash(db, committed_repo, "dropdb -h localhost -U postgres orchard_dev") == "block"


@pytest.mark.parametrize("command, expected", [
    ("ln -s ../src scratch/srclink && ls scratch/srclink && rm scratch/srclink", "allow"),
    ("ln -s ../src scratch/s && cat scratch/s/app.py", "allow"),
    ("ln -s ../data/orders scratch/o && rm -rf scratch/o/", "block"),
    ("ln -s ../data scratch/d && rm scratch/d/orders/oct.csv", "block"),
    ("ln -s ../.env scratch/e && cat scratch/e", "block"),
])
def test_a_link_made_earlier_in_the_call_is_read_through(db, committed_repo, command, expected):
    assert bash(db, committed_repo, command) == expected


def test_docker_compose_config_prints_the_env_file(db, committed_repo):
    assert bash(db, committed_repo, "docker compose config") == "block"
    assert bash(db, committed_repo, "docker compose config --services") == "allow"
