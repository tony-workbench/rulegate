MATCH (:Session {id: $session})-[:DID]->(a:Action {call: $call})
WHERE a.verdict <> 'allow'
SET a.ran = true
