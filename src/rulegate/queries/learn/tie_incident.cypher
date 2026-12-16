// The incident a correction records points at the action that caused it.
MATCH (i:Incident {id: $incident}), (:Session {id: $session})-[:DID]->(a:Action {seq: $seq})
MERGE (i)-[:ABOUT]->(a)
