// A file tool call (Edit, Write) failed, so it wrote nothing: what it would have made stale is not
// stale after all, and gate/stale never links it again.
MATCH (:Session {id: $session})-[:DID]->(a:Action {call: $call})
SET a.failed = true
WITH a
MATCH (a)-[edge:STALES]->()
DELETE edge
