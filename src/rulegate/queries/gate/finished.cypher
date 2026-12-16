// A call ran and worked: each of its actions that its success vouches for is done.
MATCH (:Session {id: $session})-[:DID]->(a:Action {call: $call})
WHERE a.sure = true
SET a.done = true
