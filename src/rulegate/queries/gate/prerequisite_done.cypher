// The latest action in this session that did the required kind on the target or a folder holding
// it (a walk up the path tree from the target), and the edits that made it stale since: the
// (edit)-[:STALES]->(it) edges (gate/stale), kept to edits inside this action's target.
// The walk starts at the target's :Path node, or, when no action was recorded at the target yet,
// at the nearest folder above it that has one ($chain: the target, then each folder above it).
// The check only reads.
// A prerequisite counts once it ran and worked (done, set after the call by finished), or when an
// earlier action of the same call surely worked before this one runs (`backup && rm`: $assured).
// The other actions of the same simple command ($part: emptying a file is its delete and its write)
// are one change with this one, so they do not make the prerequisite stale for it.
// A step run with no files named (names_nothing: `./scripts/backup.sh` alone) counts for no file.
UNWIND $chain AS folder
MATCH (start:Path {path: folder})
WITH start ORDER BY size(start.path) DESC LIMIT 1
MATCH (start)-[:INSIDE*0..64]->(:Path)<-[:AT]-(p:Action)<-[:DID]-(:Session {id: $session})
MATCH (p)-[:IS]->(:ActionKind)-[:KIND_OF*0..20]->(:ActionKind {id: $required})
WHERE (p.done = true OR (p.call = $call AND p.step IN $assured)) AND NOT coalesce(p.names_nothing, false)
OPTIONAL MATCH (w:Action)-[:STALES]->(p)
WHERE NOT (w.call = $call AND w.part = $part)
  AND EXISTS { (w)-[:AT]->(:Path)-[:INSIDE*0..64]->(:Path {path: $target}) }
WITH p, collect(w.target) AS changed_after, collect(w.text) AS changed_by
RETURN p.seq AS seq, p.text AS done_by, changed_after, changed_by ORDER BY p.seq DESC LIMIT 1
