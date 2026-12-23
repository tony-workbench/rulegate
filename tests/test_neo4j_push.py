"""`relate push` copies the orchard rule graph into Neo4j, and Neo4j decides the same way.

Runs only when RULEGATE_NEO4J_ENV names an env file with NEO4J_URI (the HTTP Query API, such as
http://localhost:7474), NEO4J_USERNAME and NEO4J_PASSWORD, and optionally NEO4J_DATABASE. It pushes
into that database, so point it at an empty one. scripts/push_to_neo4j.sh shows how to start one.
"""

import base64
import json
import os
import shutil
import subprocess
import urllib.request
from pathlib import Path

import pytest
import relate

from rulegate import classify, gate

ROOT = Path(__file__).parent.parent
ORCHARD = ROOT / "examples" / "orchard"
ENV_FILE = os.environ.get("RULEGATE_NEO4J_ENV", "")

pytestmark = pytest.mark.skipif(not ENV_FILE or not Path(ENV_FILE).is_file(),
                                reason="set RULEGATE_NEO4J_ENV to a Neo4j env file to run")

LABELS = "MATCH (n) UNWIND labels(n) AS label RETURN label, count(*) AS count ORDER BY label"
TYPES = "MATCH ()-[e]->() RETURN type(e) AS type, count(*) AS count ORDER BY type"
NODES = "MATCH (n) RETURN labels(n)[0] AS label, n.id AS id, properties(n) AS properties ORDER BY label, id"
EDGES = "MATCH (a)-[e]->(b) RETURN a.id AS a, type(e) AS type, b.id AS b, properties(e) AS properties ORDER BY a, type, b"

ACTIONS = ["rm -rf db", "rm -rf src", "git push --force origin main"]


class Neo4j:
    """Just enough of a Relate connection for the gate's read queries, over the HTTP Query API."""

    def __init__(self, env_file):
        env = dict(line.strip().split("=", 1) for line in Path(env_file).read_text().splitlines() if "=" in line)
        self.url = f"{env['NEO4J_URI'].rstrip('/')}/db/{env.get('NEO4J_DATABASE') or 'neo4j'}/query/v2"
        self.auth = "Basic " + base64.b64encode(f"{env['NEO4J_USERNAME']}:{env['NEO4J_PASSWORD']}".encode()).decode()

    def execute(self, statement, parameters=None):
        request = urllib.request.Request(
            self.url, data=json.dumps({"statement": statement, "parameters": parameters or {}}).encode(),
            headers={"Content-Type": "application/json", "Accept": "application/json", "Authorization": self.auth})
        with urllib.request.urlopen(request, timeout=30) as response:
            body = json.load(response)
        assert not body.get("errors"), body["errors"]
        data = body["data"]
        return Rows([dict(zip(data["fields"], values)) for values in data["values"]])


class Rows(list):
    def single(self):
        return self[0] if self else None

    def fetchall(self):
        return list(self)


@pytest.fixture(scope="module")
def stores(tmp_path_factory):
    """The orchard store (a copy), Neo4j after a push, and a store pulled back from Neo4j."""
    work = tmp_path_factory.mktemp("neo4j")
    local = work / "orchard.rl"
    shutil.copy(ORCHARD / "store.rl", local)
    env = {**os.environ, "RELATE_TELEMETRY": "off"}

    def run(*args):
        done = subprocess.run(["relate", *args], env=env, capture_output=True, text=True, timeout=300)
        assert done.returncode == 0, done.stdout[-2000:] + done.stderr[-2000:]
        return done.stdout

    run("push", "--to", ENV_FILE, "--merge-key", "Meta:id", "-d", str(local))
    # A second push changes nothing: every node merges on its id, every relationship on its two ends.
    again = json.loads(run("push", "--to", ENV_FILE, "--merge-key", "Meta:id", "-d", str(local), "--json").splitlines()[0])
    assert sum(e["created"] for e in again["entities"]) == 0

    pulled = work / "pulled.rl"
    run("pull", "--from", ENV_FILE, "-d", str(pulled),
        "--query", "MATCH (n) RETURN n; MATCH (a)-[e]->(b) RETURN a, e, b")
    return relate.connect(str(local), read_only=True), Neo4j(ENV_FILE), relate.connect(str(pulled), read_only=True)


def rows(db, query, parameters=None):
    """Rows as plain JSON values: the Query API sends a date as its ISO text, Relate as a date."""
    return json.loads(json.dumps([dict(row) for row in db.execute(query, parameters)], default=str))


def rule_rows(db, parameters):
    """The gate's rules for one action. The lists a pattern comprehension builds have no set order."""
    return [{k: sorted(v) if isinstance(v, list) else v for k, v in row.items()}
            for row in rows(db, gate.APPLICABLE, parameters)]


def test_neo4j_holds_every_node_and_relationship_of_the_store(stores):
    local, neo4j, _ = stores
    for query in (LABELS, TYPES, NODES, EDGES):
        assert rows(neo4j, query) == rows(local, query), query
    # Dates stay dates in Neo4j, not text.
    kinds = rows(neo4j, "MATCH (n) WHERE n.on IS NOT NULL OR n.created IS NOT NULL "
                        "RETURN DISTINCT valueType(coalesce(n.on, n.created)) AS type")
    assert kinds == [{"type": "DATE NOT NULL"}]


def test_pull_brings_the_same_graph_back(stores):
    local, _, pulled = stores
    for query in (LABELS, TYPES, NODES, EDGES):
        assert rows(pulled, query) == rows(local, query), query


@pytest.mark.parametrize("command", ACTIONS)
def test_neo4j_finds_the_same_rules_and_decision(stores, command):
    local, neo4j, _ = stores
    root = str(ORCHARD / "files")
    call = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": root}
    for action in classify.classify(local, call, root):
        scope = gate.scope_of(local, action.target)
        assert gate.scope_of(neo4j, action.target) == scope
        params = {"scope": scope, "kind": action.kind, "target": action.target, "subtree": bool(action.subtree),
                  "resources": action.resources, "all_resources": [] if action.unknown else action.all_resources,
                  "destinations": list(getattr(action, "destinations", None) or [])}
        found = rule_rows(neo4j, params)
        assert found and found == rule_rows(local, params)
        assert gate.check(neo4j, action).to_dict() == gate.check(local, action).to_dict()
