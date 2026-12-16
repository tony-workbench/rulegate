// A path's place in the path tree, made on first use: the path and every folder above it are
// :Path nodes, each INSIDE the next, up to '' (the repository). $chain is the path, then each
// folder above it (gate.chain): ["src/app.py", "src", ""].
MERGE (:Path {path: ''})
WITH 1 AS one
UNWIND range(0, size($chain) - 2) AS i
MERGE (inner:Path {path: $chain[i]})
MERGE (outer:Path {path: $chain[i + 1]})
MERGE (inner)-[:INSIDE]->(outer)
