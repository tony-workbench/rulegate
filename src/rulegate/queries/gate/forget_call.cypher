MATCH (:Session {id: $session})-[:DID]->(a:Action {call: $call})
DETACH DELETE a
