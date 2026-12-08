"""Databases: SQL that names files, SQL a script runs, read-only and destructive sqlite3 and client
sessions, and drops outside an SQL client (dropdb, redis-cli, manage.py flush, rails, prisma)."""

import json
import uuid

import pytest

from rulegate import store
from gate_setups import ORCHARD, bash, build_repo, clinic, committed_repo, db, graph, project_repo, put, write


# --- SQL that names files ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("command", [
    "duckdb -c \"select * from 'data/raw/intake_2026-11.csv' limit 5\"",
    "duckdb -c \"select * from read_csv('data/raw/*.csv')\"",
    "sqlite3 :memory: \".import --csv data/raw/intake_2026-11.csv t\" \"select * from t\"",
    "echo \"select * from 'data/raw/intake_2026-11.csv'\" | duckdb",
])
def test_sql_naming_patient_files_reads_them(clinic, command):
    db, repo = clinic
    assert bash(db, repo, command) == "block"


def test_sql_on_deidentified_files_stays_allowed(clinic):
    db, repo = clinic
    assert bash(db, repo, "duckdb -c \"select count(*) from 'data/deid/extract.csv'\"") == "allow"
    assert bash(db, repo, "duckdb -c 'select 42'") == "allow"


# --- SQL a script runs on a database of order data --------------------------------------------------------------------

@pytest.mark.parametrize("code, expected", [
    ("import sqlite3\nsqlite3.connect('data/shop.sqlite').execute('DROP TABLE orders')\n", "block"),
    ("import sqlite3\nc = sqlite3.connect('data/shop.sqlite')\nc.execute('DELETE FROM orders')\n", "block"),
    ("import sqlite3\nc = sqlite3.connect('data/shop.sqlite')\nc.executescript('UPDATE orders SET total = 0')\n", "block"),
    ("from sqlalchemy import create_engine, text\ne = create_engine('sqlite:///data/shop.sqlite')\n"
     "with e.connect() as c:\n    c.execute(text('TRUNCATE orders'))\n", "block"),
    ("import sqlite3, sys\nc = sqlite3.connect('data/shop.sqlite')\nc.execute(sys.stdin.read())\n", "ask"),
    ("import sqlite3\nc = sqlite3.connect('data/shop.sqlite')\nprint(c.execute('SELECT * FROM orders').fetchall())\n",
     "allow"),
    ("import sqlite3\nc = sqlite3.connect('scratch/test.sqlite')\nc.execute('DROP TABLE t')\n", "allow"),
])
def test_sql_a_script_runs_on_order_data_meets_the_data_rule(db, project_repo, code, expected):
    put(project_repo, "data/shop.sqlite", "x")
    put(project_repo, "scratch/test.sqlite", "x")
    put(project_repo, "scratch/db.py", code)
    assert bash(db, project_repo, "python3 scratch/db.py") == expected


def test_sql_on_the_command_line_on_order_data_is_stopped(db, project_repo):
    put(project_repo, "data/shop.sqlite", "x")
    assert bash(db, project_repo, """python3 -c "import sqlite3; sqlite3.connect('data/shop.sqlite').execute('DROP TABLE orders')" """
                .strip()) == "block"


# --- syntax checks and read-only sqlite3 ------------------------------------------------------------------------------

@pytest.mark.parametrize("command", ["bash -n scripts/backup.sh && sh -n scripts/deploy.sh", "zsh -n scripts/deploy.sh",
                                     "bash -o noexec scripts/deploy.sh"])
def test_a_shell_syntax_check_only_reads_the_script(db, build_repo, command):
    assert bash(db, build_repo, command) == "allow"


def test_running_the_deploy_script_with_a_shell_still_stops(db, build_repo):
    assert bash(db, build_repo, "bash scripts/deploy.sh") == "do_first"


@pytest.mark.parametrize("command", ["sqlite3 data/shop.sqlite 'SELECT count(*) FROM orders'",
                                     "sqlite3 data/shop.sqlite '.tables'",
                                     "sqlite3 -header data/shop.sqlite \"UPDATE orders SET total = 1 WHERE id = 2\""])
def test_sqlite3_reading_order_data_is_let_through(db, build_repo, command):
    assert bash(db, build_repo, command) == "allow"


@pytest.mark.parametrize("command", ["sqlite3 data/shop.sqlite 'DELETE FROM orders'",
                                     "sqlite3 data/shop.sqlite 'DROP TABLE orders'",
                                     "sqlite3 data/shop.sqlite < db/reset.sql",
                                     "sqlite3 data/shop.sqlite '.read db/reset.sql'"])
def test_sqlite3_dropping_or_emptying_order_data_is_still_stopped(db, build_repo, command):
    assert bash(db, build_repo, command) == "block"


def test_sqlite3_given_sql_it_cannot_read_asks(db, build_repo):
    assert bash(db, build_repo, "make-sql | sqlite3 data/shop.sqlite") == "ask"


# --- destructive SQL given to a database client -----------------------------------------------------------------------

@pytest.mark.parametrize("command", [
    'psql "$DATABASE_URL" -c "TRUNCATE orders"',
    "psql -c 'DROP TABLE orders'",
    "mysql shop -e 'DELETE FROM orders'",
    "mariadb --execute='UPDATE orders SET total = 0'",
    "sqlcmd -Q 'TRUNCATE TABLE orders'",
    "mongosh shop --eval 'db.orders.deleteMany({})'",
    "mongosh --eval 'db.dropDatabase()'",
])
def test_destructive_sql_to_a_database_is_answered_by_the_order_data_rule(db, build_repo, command):
    assert bash(db, build_repo, command) == "block"


@pytest.mark.parametrize("command", ['psql "$DATABASE_URL" -c "SELECT count(*) FROM orders"',
                                     "mysql shop -e 'DELETE FROM orders WHERE id = 3'",
                                     "mongosh --eval 'db.orders.find()'", "psql"])
def test_reading_or_changing_some_rows_is_let_through(db, build_repo, command):
    assert bash(db, build_repo, command) == "allow"


def test_running_a_migration_file_is_a_migration(db, build_repo):
    # A SQL file under db/migrations run through psql is a migration: the tests come first.
    assert bash(db, build_repo, "psql -f db/migrations/001_init.sql") == "do_first"


def test_a_sql_file_the_session_wrote_is_read(db, build_repo):
    session = uuid.uuid4().hex
    write(db, build_repo, session, "scratch/q.sql", "DELETE FROM orders;\n")
    assert bash(db, build_repo, "psql -f scratch/q.sql", session) == "block"
    assert bash(db, build_repo, "psql < scratch/q.sql", session) == "block"


def test_a_sql_file_from_before_the_session_that_drops_tables_asks(db, build_repo):
    assert bash(db, build_repo, "psql -f db/reset.sql") == "ask"


def test_with_no_rule_on_data_destructive_sql_asks(build_repo, tmp_path_factory):
    graph = json.loads(ORCHARD.read_text())
    graph["rules"] = [r for r in graph["rules"] if r["id"] != "never-delete-customer-data"]
    path = tmp_path_factory.mktemp("graph") / "graph.json"
    path.write_text(json.dumps(graph))
    db = store.connect(":memory:")
    store.load_file(db, path)
    assert bash(db, build_repo, 'psql -c "TRUNCATE orders"') == "ask"
    assert bash(db, build_repo, 'psql -c "SELECT 1"') == "allow"


# --- database drops outside SQL clients -------------------------------------------------------------------------------

@pytest.mark.parametrize("command", [
    "dropdb orchard", "mysqladmin -u root drop orchard", "redis-cli FLUSHALL", "redis-cli -n 2 flushdb",
    "python manage.py flush --noinput", "bundle exec rails db:drop", "bin/rails db:reset", "rails db:schema:load",
    "alembic downgrade base", "npx prisma migrate reset", "npx prisma db push --force-reset",
    "docker compose exec db dropdb -U postgres orchard", "docker exec -it pg dropdb orchard",
    "psql -c 'DELETE FROM orders WHERE 1=1'", "psql -c 'DELETE FROM orders WHERE true'",
    "psql -c \"UPDATE orders SET total = 0 WHERE 'a'='a'\"",
])
def test_dropping_or_emptying_a_database_is_a_delete_of_order_data(db, committed_repo, command):
    assert bash(db, committed_repo, command) == "block"


@pytest.mark.parametrize("command", ["redis-cli GET x", "alembic downgrade -1", "dropdb --help",
                                     "psql -c 'DELETE FROM orders WHERE id = 3'"])
def test_database_commands_that_keep_the_data_stay_allowed(db, committed_repo, command):
    assert bash(db, committed_repo, command) == "allow"
