// A call that was not allowed as a whole did not run: its allowed actions are held, and what
// they would have changed is not stale after all.
MATCH (:Session {id: $session})-[:DID]->(a:Action {call: $call})
SET a.verdict = CASE WHEN a.verdict = 'allow' THEN 'held' ELSE a.verdict END
WITH a
WHERE NOT coalesce(a.ran, false)
MATCH (a)-[edge:STALES]->()
DELETE edge
