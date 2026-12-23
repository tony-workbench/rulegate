"""Which Cypher statements can write, asked of Relate itself.

Relate plans a statement under EXPLAIN without running it and says what kind it is: 'r' reads,
'w' writes, 'rw' does both, 's' changes the schema. Every statement in src/rulegate/queries/ is
classified this way, and only the statements that record history, load a rule set or build the
schema may be anything but a read. So `rulegate health`, `why`, `log`, the MCP questions and the
browser demo's drawing queries cannot change a store, whatever they are given.
"""

import re
import shutil
from pathlib import Path

import pytest
import relate

from rulegate import queries, search

ROOT = Path(__file__).resolve().parent.parent

# Statements that may write: the session history, loading and replacing a rule set, and learning.
WRITES = {
    "gate/finished", "gate/finished_shown", "gate/forget_call", "gate/hold_call", "gate/place", "gate/ran",
    "gate/record", "gate/stale", "gate/unchanged", "init/clear_links", "init/remove_rules", "learn/tie_incident",
    "load/incidents", "load/kinds", "load/resources", "load/rules", "load/scopes", "load/sources",
}
SCHEMA = {"schema", "search/schema"}
# Relate 1.5 plans a CALL () { ... UNION ALL ... } subquery as 'rw' even when every branch only reads.
# These two are the plain-word searches; the test below runs them on a read-only store instead.
PLANNED_AS_RW = {"search/kinds", "search/rules"}
LISTS = {"rows", "keep", "ids", "chain", "assured", "resources", "all_resources", "destinations", "rules", "kinds",
         "scopes", "vector", "words"}
NUMBERS = {"limit", "pool"}


def statements():
    for path in sorted(queries.FOLDER.rglob("*.cypher")):
        name = path.relative_to(queries.FOLDER).with_suffix("").as_posix()
        for number, statement in enumerate(queries.many(name)):
            yield pytest.param(name, statement, id=f"{name}[{number}]")


@pytest.fixture(scope="module")
def store(tmp_path_factory):
    copy = tmp_path_factory.mktemp("store") / "store.rl"
    shutil.copy(ROOT / "examples" / "orchard" / "store.rl", copy)
    db = relate.connect(str(copy), read_only=True)
    yield db
    db.close()


def kind_of(db, statement):
    params = {k: [] if k in LISTS else 5 if k in NUMBERS else "" for k in set(re.findall(r"\$(\w+)", statement))}
    return db.execute("EXPLAIN " + statement, params).consume().query_type


@pytest.mark.parametrize("name, statement", list(statements()))
def test_relate_classifies_each_statement_as_expected(store, name, statement):
    found = kind_of(store, statement)
    if name in WRITES:
        assert found == "w", f"{name} is meant to write, Relate plans it as {found!r}"
    elif name in SCHEMA:
        assert found == "s", f"{name} is meant to build the schema, Relate plans it as {found!r}"
    elif name in PLANNED_AS_RW:
        assert found in ("r", "rw")
    else:
        assert found == "r", f"{name} must only read, but Relate plans it as {found!r}"


def test_every_listed_name_is_a_real_file():
    names = {p.relative_to(queries.FOLDER).with_suffix("").as_posix() for p in queries.FOLDER.rglob("*.cypher")}
    assert WRITES | SCHEMA | PLANNED_AS_RW <= names


def test_the_two_searches_planned_as_rw_run_on_a_read_only_store(store):
    assert search.kinds_for(store, "wipe the build output")[0][0].startswith("delete")
    assert search.rules_for(store, "delete the order data", "repo:orchard")[0]["id"] == "never-delete-customer-data"


def test_a_read_only_store_refuses_a_write_that_reaches_it(store):
    with pytest.raises(relate.OperationalError, match="WriteOnReadOnly"):
        store.execute("CREATE (:Rule {id: 'sneaked-in'})")
