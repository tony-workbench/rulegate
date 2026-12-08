// An edit makes an earlier prerequisite of its session stale when it changes files the
// prerequisite's target holds: (edit)-[:STALES]->(prerequisite). "Holds" is a walk up the path
// tree from the edit's target to the prerequisite's. A prerequisite is an action of a kind some
// rule REQUIRES (or a kind under it). The edit is an action of a kind marked `changes` that counts
// as run: allowed, or approved by the owner (gate/hold_call takes the edge away again when the
// call as a whole is not allowed). Removing files (a kind marked `removes`) leaves a copy taken
// before it (a kind marked `copies`, like a backup) whole, so it stales no copy.
// Written for the actions of one call ($session, $call), or, when both are null, for the whole
// history (after rules are loaded, since a new rule can make an earlier action a prerequisite).
// A change outside the repository (an absolute target, as /tmp/x) stales nothing inside it, and neither does a
// change of build output, a cache or a tool's log (`scratch`, see classify.scratch_path): it changes no code.
MATCH (s:Session)-[:DID]->(w:Action)-[:AT]->(at:Path)
WHERE ($session IS NULL OR s.id = $session) AND ($call IS NULL OR w.call = $call)
  AND (w.verdict = 'allow' OR w.ran = true) AND NOT coalesce(w.failed, false)
  AND NOT coalesce(w.scratch, false)
MATCH (w)-[:IS]->(:ActionKind)-[:KIND_OF*0..20]->(c:ActionKind {changes: true})
MATCH (at)-[:INSIDE*0..64]->(:Path)<-[:AT]-(p:Action)<-[:DID]-(s)
WHERE p.seq < w.seq
  AND NOT (w.target STARTS WITH '/' AND NOT p.target STARTS WITH '/')
  AND EXISTS { (p)-[:IS]->(:ActionKind)-[:KIND_OF*0..20]->(:ActionKind)<-[:REQUIRES]-(:Rule) }
  AND NOT (c.removes = true AND EXISTS { (p)-[:IS]->(:ActionKind)-[:KIND_OF*0..20]->(:ActionKind {copies: true}) })
MERGE (w)-[:STALES]->(p)
